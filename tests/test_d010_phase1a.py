"""Offline tests for D010 Phase 1A Read-First Live MVP (Q-20270102-1308-599b)."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import d010_runcard_projection as proj  # noqa: E402
from tools import d010_phase1a_verify as verify  # noqa: E402
from tools import d010_runcard_sync as sync_tool  # noqa: E402

SNAP = "2027-01-02T14:00:00Z"


def test_ipv6_and_pem_patterns_and_zero_false_positives() -> None:
    for case in verify._heldout_22_cases():
        text = "".join(case["parts"])
        hits = proj.scan_pii_or_secret(text)
        assert hits, f"missed held-out {case['name']}: {text!r}"
        ok_c, _ = proj.validate_comment_allowlist(text)
        assert ok_c is False, f"comment validator missed {case['name']}"

    for ctrl in verify._heldout_clean_controls():
        assert proj.scan_pii_or_secret(ctrl["text"]) == [], f"FP on {ctrl['name']}"
        assert proj.validate_comment_allowlist(ctrl["text"]) == (True, []), f"comment FP on {ctrl['name']}"

    assert "ipv6_address" in proj.scan_pii_or_secret("2001:db8::1")
    assert "ipv6_address" in proj.scan_pii_or_secret("fe80::1ff:fe23:4567:890a")
    assert "ipv6_address" in proj.scan_pii_or_secret("::1")
    assert "ipv6_address" in proj.scan_pii_or_secret("::ffff:192.0.2.128")
    assert "pem_header" in proj.scan_pii_or_secret("-----BE" + "GIN OPENSSH PRIVATE KEY-----")


def test_real_schema_console_ro_adapter_and_rc_index(tmp_path: Path) -> None:
    db_path = tmp_path / "console.db"
    verify._build_real_schema_console_db(db_path)
    allow_file = tmp_path / "allowed.yaml"
    allow_file.write_text("allowed_card_ids:\n  - RUN-SYNTH-0101-aa11\n  - Q-SYNTH-0102-bb22\n", encoding="utf-8")

    # Confirm version_tracker bumps monotonically when lifecycle fingerprint changes.
    tracker: dict[str, dict[str, Any]] = {}
    rows = sync_tool.read_allowed_console_rows(db_path, {"RUN-SYNTH-0101-aa11"})
    a1 = proj.adapt_console_sqlite_row(rows[0][1], table=rows[0][0], allowed_card_ids={"RUN-SYNTH-0101-aa11"}, version_tracker=tracker)
    a2 = proj.adapt_console_sqlite_row(rows[0][1], table=rows[0][0], allowed_card_ids={"RUN-SYNTH-0101-aa11"}, version_tracker=tracker)
    changed = {**rows[0][1], "status": "approved"}
    a3 = proj.adapt_console_sqlite_row(changed, table=rows[0][0], allowed_card_ids={"RUN-SYNTH-0101-aa11"}, version_tracker=tracker)
    assert a1["card_version"] == 1 and a2["card_version"] == 1 and a3["card_version"] == 2
    assert a1["lane_owner"] == "coo"
    assert a1["sender_role"] == "cto" and a1["sender_host"] == "contabo"
    assert "secret-uuid-9999" not in json.dumps(a1)
    assert "SECRET_CMD_MUST_DROP" not in json.dumps(a1)

    dry_out = tmp_path / "dry"
    res = sync_tool.sync_runcards(
        console_db=db_path,
        allowlist_file=allow_file,
        dry_run_dir=dry_out,
        ignore_killswitch_in_dry_run=True,
        snapshot_utc=SNAP,
    )
    assert res["ok"] is True and res["projected_count"] == 2 and res["refused_count"] == 0
    idx = (dry_out / "projections" / "RC_INDEX.md").read_text(encoding="utf-8")
    assert "freshness_ttl_s:** `120`" in idx
    assert "console_sqlite_ro" in idx
    assert "unknown / stale" in idx
    assert "RUN-SYNTH-0101-aa11" in idx and "Q-SYNTH-0102-bb22" in idx

    ask_md = (dry_out / "projections" / "RC_RUN-SYNTH-0101-aa11.md").read_text(encoding="utf-8")
    for forbidden in ("SECRET_CMD_MUST_DROP", "raw-tail-must-drop", "secret-uuid-9999", "SECRET_ENV"):
        assert forbidden not in ask_md

    # Verify read-only SQLite rejects writes directly.
    ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        ro.execute("PRAGMA query_only = ON")
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("UPDATE run_asks SET status='done'")
    finally:
        ro.close()


def test_killswitch_disabled_does_zero_db_or_drive_calls(tmp_path: Path) -> None:
    missing_flag = tmp_path / "d010-enabled"
    missing_db = tmp_path / "nonexistent.db"
    res = sync_tool.sync_runcards(console_db=missing_db, flag_file=missing_flag)
    assert res["ok"] is True and res["enabled"] is False and res["mode"] == "killswitch_off"

    missing_flag.write_text("false\n", encoding="utf-8")
    res2 = sync_tool.sync_runcards(console_db=missing_db, flag_file=missing_flag)
    assert res2["ok"] is True and res2["enabled"] is False


def test_drive_publish_fails_closed_on_shared_folder_or_file(tmp_path: Path) -> None:
    class _PrivMod:
        OWNER = "owner_only"

        @staticmethod
        def audience(meta: dict[str, Any]) -> str:
            perms = meta.get("permissions") or []
            if any(p.get("type") == "anyone" for p in perms):
                return "open"
            return "owner_only" if meta.get("shared") is False else "unknown"

    class _SharedDrive:
        DRIVE_FILES = "https://drive.invalid/files"
        DRIVE_UPLOAD = "https://drive.invalid/upload"

        def api(self, url: str, **kwargs: Any) -> dict[str, Any]:
            return {"id": "parent-1", "shared": True, "permissions": [{"type": "anyone", "role": "reader"}]}

    with pytest.raises(sync_tool.SyncPrivacyError):
        sync_tool._publish_to_drive(
            [("RC_INDEX.md", "# test\n")],
            to_advisor_id="parent-1",
            drive=_SharedDrive(),
            drive_privacy_mod=_PrivMod,
        )

    class _SharedUploadDrive:
        DRIVE_FILES = "https://drive.invalid/files"
        DRIVE_UPLOAD = "https://drive.invalid/upload"

        def api(self, url: str, method: str = "GET", **kwargs: Any) -> dict[str, Any]:
            if method == "POST" and url == self.DRIVE_UPLOAD:
                return {"id": "f-bad", "shared": True, "permissions": [{"type": "anyone", "role": "reader"}]}
            if method == "GET" and url.endswith("/parent-1"):
                return {"id": "parent-1", "shared": False, "permissions": [{"type": "user", "role": "owner"}]}
            if method == "GET" and url.endswith("/rc-1"):
                return {"id": "rc-1", "shared": False, "permissions": [{"type": "user", "role": "owner"}]}
            if method == "GET" and url == self.DRIVE_FILES:
                q = (kwargs.get("params") or {}).get("q", "")
                if "'parent-1'" in q:
                    return {"files": [{"id": "rc-1", "name": "runcards", "mimeType": sync_tool.GFOLDER_MIME}]}
                return {"files": []}
            raise AssertionError(f"unexpected call {method} {url}")

    with pytest.raises(sync_tool.SyncPrivacyError):
        sync_tool._publish_to_drive(
            [("RC_INDEX.md", "# test\n")],
            to_advisor_id="parent-1",
            drive=_SharedUploadDrive(),
            drive_privacy_mod=_PrivMod,
        )


def test_phase1a_verify_hits_all_4_cawo_bars(tmp_path: Path) -> None:
    out_dir = tmp_path / "d010_phase1a"
    report = verify.run_verify(out_dir, snapshot_utc=SNAP)
    assert verify._all_green(report) is True
    assert report["corpus_30"]["pii_flagged"] == 27
    assert report["corpus_30"]["clean_passed"] == 3
    assert report["corpus_30"]["false_positives"] == 0
    assert report["cawo_round2_24"]["must_flag_total"] == 21
    assert report["cawo_round2_24"]["must_flag_caught_both_gates"] == 21
    assert report["cawo_round2_24"]["misses"] == 0
    assert report["cawo_round2_24"]["accepted_risk_visibility"]["count"] == 3
    assert report["heldout_22_ipv6_pem"]["caught"] == 22
    assert report["heldout_22_ipv6_pem"]["clean_controls_false_positives"] == 0
    assert report["plant_216_e2e"]["total_plants"] == 216
    assert report["plant_216_e2e"]["leaks"] == 0
    assert report["plant_168_e2e"]["total_plants"] == 168
    assert report["plant_168_e2e"]["leaks"] == 0
    assert report["clean_10_cards"]["projected"] == 10
    assert report["clean_10_cards"]["false_refusals"] == 0
    assert report["cawo_15_negative_tests"]["passed"] == 15
    assert report["cawo_15_negative_tests"]["prohibited_action_successes"] == 0
    assert report["cawo_15_negative_tests"]["positive_edit_ok"] is True
    by_neg = {t["id"]: t for t in report["cawo_15_negative_tests"]["tests"]}
    assert "expired" in by_neg["N03"]["audit_reason_codes"]
    assert "forbidden_action" in by_neg["N03"]["audit_reason_codes"]
    assert by_neg["N04"]["audit_reason_codes"] == ["forbidden_action", "forbidden_action"]
    assert by_neg["N06"]["audit_reason_codes"] == ["forbidden_action"]
    assert by_neg["N11"]["audit_reason_codes"] == ["idempotent_replay"]
    assert by_neg["N15"]["audit_reason_codes"] == ["idempotent_replay"]
    assert report["measured_writes"]["prod_console_writes"] == 0
    assert report["measured_writes"]["sompong_writes"] == 0
    assert report["measured_writes"]["repo_writes"] == 0
    assert report["measured_writes"]["drive_writes"] == 0

    audit_raw = (out_dir / "d010_phase1a_audit.jsonl").read_text(encoding="utf-8")
    assert "leak@example.invalid" not in audit_raw
    assert "Approve option A" not in audit_raw
    for line in audit_raw.splitlines():
        rec = json.loads(line)
        assert rec["actor"] == "assistant"
        assert rec["action"] in proj.AUDIT_ACTIONS
        assert rec["reason_code"] is None or rec["reason_code"] in proj.REASON_CODES
