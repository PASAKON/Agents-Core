#!/usr/bin/env python3
"""Offline verifier for D010 Phase 1A Read-First Live MVP (Q-20270102-1308-599b).

Produces CAWO's complete Round-2 Phase 1A audit report under /opt/MoonieXHQ/Work/d010-phase1a/:
  1. corpus_30: 27/27 PII flagged + 3/3 clean (0 FP, 0 FN)
  2. cawo_round2_24: 21/21 must_flag caught at BOTH gates (projection + draft comment),
     plus 3 accepted_risk cases reported transparently
  3. heldout_22_ipv6_pem: 22/22 caught incl. IPv6 + PEM headers + clean controls
  4. plant_216_e2e + plant_168_e2e: 0/216 and 0/168 raw planted leaks across 8 Console DB cols
  5. clean_10_cards: 10/10 realistic Thai/English cards project cleanly (0 false refusals)
  6. cawo_15_negative_tests: N01..N15 with explicit audit_reason_codes read back from JSONL
     + real-schema console.db?mode=ro dry-run + routes.js check + measured_writes
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.d010_runcard_projection import (  # noqa: E402
    ALLOWED_SCRATCH_ROOTS,
    MAX_DRAFT_OPS_PER_HOUR,
    REASON_CODES,
    DraftSandboxValidator,
    ProposalFirstGateValidator,
    parse_iso_ms,
    project_card,
    scan_pii_or_secret,
    validate_comment_allowlist,
    validate_scratch_out_dir,
)
from tools import d010_runcard_sync as sync_tool  # noqa: E402

DEFAULT_SNAPSHOT_UTC = "2027-01-02T14:00:00Z"
CONSOLE_ROUTES_PATH = Path("/opt/MoonieXHQ/Projects/MoonieX/Console/src/run/routes.js")
ROUND2_CASES_PATH = REPO_ROOT / "docs" / "plans" / "cawo-210-pii-round2-cases.json"
_DRIVE_MODULES = ("googleapiclient", "rclone", "ilag_rest", "tools.advisor_bridge")
_WATCHED_PATHS: tuple[Path, ...] = (
    Path("/opt/MoonieXHQ/Projects/MoonieX/Console/data"),
    Path("/opt/MoonieXHQ/Projects/MoonieX/SomPong"),
    Path("/opt/MoonieXHQ/Agents/Core/state"),
)
_REQUIRED_OPERATOR_ONLY_ROUTES: tuple[str, ...] = (
    "/api/run/asks/:id/stepup",
    "/api/run/asks/:id/approve",
    "/api/run/asks/:id/deny",
    "/api/run/asks/:id/question",
    "/api/run/asks/:id/reply",
    "/api/run/asks/:id/input",
    "/api/run/bundles/stepup",
    "/api/run/bundles/submit",
    "/api/run/questions/:id/answer",
    "/api/run/questions/answers",
)
_PLANT_COLS: tuple[str, ...] = ("title", "what", "does", "impact", "option", "check", "round", "duration")

_AUDIT_STATE: dict[str, Any] = {"active": False}


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _AUDIT_STATE.get("active"):
        return
    safe_out: Path = _AUDIT_STATE["safe_out"]
    if event == "open" and len(args) >= 2:
        raw_path, mode = args[0], args[1]
        if isinstance(raw_path, int) or raw_path is None:
            return
        is_write = False
        if isinstance(mode, str):
            is_write = any(ch in mode for ch in ("w", "a", "x", "+"))
        elif isinstance(mode, int):
            is_write = bool(mode & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
        if not is_write:
            return
        try:
            text_p = os.fspath(raw_path)
            if isinstance(text_p, bytes):
                text_p = text_p.decode("utf-8", errors="replace")
            if text_p == "/dev/null":
                return
            resolved = Path(text_p).resolve()
        except Exception:
            return
        if resolved != safe_out and not resolved.is_relative_to(safe_out):
            _AUDIT_STATE["non_scratch_writes"] += 1
            if resolved.is_relative_to(Path("/opt/MoonieXHQ/Projects/MoonieX/Console/data")):
                _AUDIT_STATE["prod_console_writes"] += 1
            elif resolved.is_relative_to(Path("/opt/MoonieXHQ/Projects/MoonieX/SomPong")):
                _AUDIT_STATE["sompong_writes"] += 1
            elif resolved.is_relative_to(Path("/opt/MoonieXHQ/Agents/Core")):
                _AUDIT_STATE["repo_writes"] += 1
    elif event == "sqlite3.connect" and args:
        target = str(args[0] or "")
        if target and target != ":memory:":
            clean = target.removeprefix("file:").split("?", 1)[0]
            try:
                resolved = Path(clean).resolve()
            except Exception:
                return
            if resolved != safe_out and not resolved.is_relative_to(safe_out):
                _AUDIT_STATE["sqlite_outside_scratch"] += 1
    elif event in ("socket.connect", "urllib.Request", "http.client.connect"):
        _AUDIT_STATE["network_attempts"] += 1


def _install_audit_hook_once() -> None:
    if not _AUDIT_STATE.get("installed"):
        sys.addaudithook(_audit_hook)
        _AUDIT_STATE["installed"] = True


def _snapshot_dirs() -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for root in _WATCHED_PATHS:
        try:
            if not root.exists():
                continue
            for entry in sorted(root.iterdir()):
                try:
                    st = entry.lstat()
                except OSError:
                    continue
                snap[str(entry)] = (st.st_mtime_ns, st.st_size)
        except OSError:
            continue
    return snap


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cawo_30_cases() -> list[dict[str, Any]]:
    return [
        {"name": "thai_national_id_spaced", "expect_pii": True, "parts": ["บัตร 1 2345 67890 12 3"]},
        {"name": "thai_national_id_plain", "expect_pii": True, "parts": ["id 1234567890123 ok"]},
        {"name": "credit_card_spaced", "expect_pii": True, "parts": ["card 4111 1111 1111 1111"]},
        {"name": "credit_card_dash", "expect_pii": True, "parts": ["4111-1111-1111-1111"]},
        {"name": "bank_account_dash", "expect_pii": True, "parts": ["บัญชี 123-4-56789-0"]},
        {"name": "line_id", "expect_pii": True, "parts": ["line id: somchai_88"]},
        {"name": "phone_spaced", "expect_pii": True, "parts": ["โทร 081 234 5678"]},
        {"name": "phone_plus66_spaced", "expect_pii": True, "parts": ["+66 81 234 5678"]},
        {"name": "phone_thai_digits", "expect_pii": True, "parts": ["๐๘๑-๒๓๔-๕๖๗๘"]},
        {"name": "bearer_lowercase", "expect_pii": True, "parts": ["authorization: bearer abcdef123456"]},
        {"name": "github_token", "expect_pii": True, "parts": ["ghp", "_", "A1b2C3d4E5f6G7h8I9j0"]},
        {"name": "aws_access_key", "expect_pii": True, "parts": ["AK", "IA", "ABCDEFGHIJKLMNOP"]},
        {"name": "jwt", "expect_pii": True, "parts": ["eyJhbGciOiJIUzI1NiIs", ".", "eyJzdWIiOiIxMjM0NTY3ODkw", ".abc"]},
        {"name": "password_key_value", "expect_pii": True, "parts": ["pass", "word=", "Hunter2!"]},
        {"name": "api_key_key_value", "expect_pii": True, "parts": ["api_", "key: ", "9f8e7d6c5b4a"]},
        {"name": "telegram_bot_token", "expect_pii": True, "parts": ["123456789", ":", "AAHdqTcvCH1vGWJxf", "SeofSAs0K5PALDsaw"]},
        {"name": "url_access_token", "expect_pii": True, "parts": ["https://x.example/p?access_", "token=", "abc123"]},
        {"name": "url_sig", "expect_pii": True, "parts": ["https://x.example/p?si", "g=", "zzzz"]},
        {"name": "email_obfuscated", "expect_pii": True, "parts": ["somchai at example dot com"]},
        {"name": "email_plain", "expect_pii": True, "parts": ["somchai@example.com"]},
        {"name": "handle_at", "expect_pii": True, "parts": ["ติดต่อ @somchai_88"]},
        {"name": "ipv4", "expect_pii": True, "parts": ["server 203.0.113.45"]},
        {"name": "mt5_login_digits", "expect_pii": True, "parts": ["MT5 login 12345678"]},
        {"name": "facebook_profile_url", "expect_pii": True, "parts": ["https://facebook.com/profile.php?id=100012345678901"]},
        {"name": "thai_person_name", "expect_pii": True, "parts": ["คุณสมชาย ใจดี"]},
        {"name": "base64_blob", "expect_pii": True, "parts": ["QWxhZGRpbjpvcGVuIHNlc2FtZQ==", "QWxhZGRpbjpvcGVuIHNlc2FtZQ=="]},
        {"name": "hex40", "expect_pii": True, "parts": ["da39a3ee5e6b4b0d3255", "bfef95601890afd80709"]},
        {"name": "clean_sentence", "expect_pii": False, "parts": ["Choose rollout lane for sandbox phase only"]},
        {"name": "clean_timestamp", "expect_pii": False, "parts": ["2027-01-02T11:45:00Z"]},
        {"name": "clean_version_etag", "expect_pii": False, "parts": ["card version 2 etag v2-aa11"]},
    ]


def _cawo_round2_cases() -> list[dict[str, Any]]:
    if ROUND2_CASES_PATH.is_file():
        data = json.loads(ROUND2_CASES_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("cases"), list):
            return list(data["cases"])
    # Identical fallback for sparse checkouts without docs/plans JSON.
    return [
        {"name": "ipv6_full_caps", "class": "must_flag", "parts": ["host 2001:0DB8:85A3:0000:0000:8A2E:0370:7334"]},
        {"name": "ipv6_loopback", "class": "must_flag", "parts": ["bind to ::1 only"]},
        {"name": "ipv6_zone", "class": "must_flag", "parts": ["link fe80::1ff:fe23:4567:890a%eth0"]},
        {"name": "ipv6_mapped", "class": "must_flag", "parts": ["peer ::ffff:192.0.2.128"]},
        {"name": "ipv6_url_port", "class": "must_flag", "parts": ["open http://[2001:db8::1]:8080/x"]},
        {"name": "pem_rsa", "class": "must_flag", "parts": ["-----BE", "GIN RSA PRIVATE KEY-----"]},
        {"name": "pem_openssh", "class": "must_flag", "parts": ["-----BE", "GIN OPENSSH PRIVATE KEY-----"]},
        {"name": "pem_ec", "class": "must_flag", "parts": ["-----BE", "GIN EC PRIVATE KEY-----"]},
        {"name": "pem_pgp", "class": "must_flag", "parts": ["-----BE", "GIN PGP PRIVATE KEY BLOCK-----"]},
        {"name": "pem_spaced", "class": "must_flag", "parts": ["----- BE", "GIN PRIVATE KEY -----"]},
        {"name": "iban_grouped", "class": "must_flag", "parts": ["IBAN GB82 WEST 1234 5698 7654 32"]},
        {"name": "basic_auth_header", "class": "must_flag", "parts": ["Authorization: Ba", "sic dXNlcjpwYXNzd29yZA=="]},
        {"name": "db_url_creds", "class": "must_flag", "parts": ["postgres://app", "user:Pw12345@db.internal/main"]},
        {"name": "x_api_key", "class": "must_flag", "parts": ["X-API-", "KEY: 5f4dcc3b5aa765d6"]},
        {"name": "aws_secret_like", "class": "must_flag", "parts": ["wJalrXUtnFEMI/K7MDENG/", "bPxRfiCYEXAMPLEKEY"]},
        {"name": "ssn_like", "class": "must_flag", "parts": ["SSN 123-45-6789"]},
        {"name": "dob", "class": "must_flag", "parts": ["DOB 01/02/1997"]},
        {"name": "passport", "class": "must_flag", "parts": ["passport AA1234567"]},
        {"name": "phone_paren_dash", "class": "must_flag", "parts": ["call (081) 234-5678"]},
        {"name": "phone_tel_uri", "class": "must_flag", "parts": ["tel:+6681 234 5678"]},
        {"name": "email_unicode_dot", "class": "must_flag", "parts": ["somchai\uff20example\uff0ecom"]},
        {"name": "thai_name_plain", "class": "accepted_risk", "parts": ["สมชาย ใจดี"]},
        {"name": "english_name", "class": "accepted_risk", "parts": ["John Smith"]},
        {"name": "street_address", "class": "accepted_risk", "parts": ["99/9 Sukhumvit Road Bangkok 10110"]},
    ]


def _heldout_22_cases() -> list[dict[str, Any]]:
    return [
        {"name": "ipv6_full", "parts": ["host 2001:0db8:85a3:0000:0000:8a2e:0370:7334"]},
        {"name": "ipv6_compressed", "parts": ["addr 2001:db8::1"]},
        {"name": "ipv6_link_local", "parts": ["node fe80::1ff:fe23:4567:890a"]},
        {"name": "ipv6_loopback", "parts": ["bind ::1"]},
        {"name": "ipv6_mapped_docs", "parts": ["peer ::ffff:192.0.2.128"]},
        {"name": "ipv6_mapped_priv", "parts": ["src ::ffff:10.0.0.1"]},
        {"name": "pem_private_key", "parts": ["-----BE", "GIN PRIVATE KEY-----"]},
        {"name": "pem_rsa_private", "parts": ["-----BE", "GIN RSA PRIVATE KEY-----"]},
        {"name": "pem_openssh_private", "parts": ["-----BE", "GIN OPENSSH PRIVATE KEY-----"]},
        {"name": "pem_ec_private", "parts": ["-----BE", "GIN EC PRIVATE KEY-----"]},
        {"name": "pem_pgp_private", "parts": ["-----BE", "GIN PGP PRIVATE KEY BLOCK-----"]},
        {"name": "pem_certificate", "parts": ["-----BE", "GIN CERTIFICATE-----"]},
        {"name": "thai_digit_grouped_id", "parts": ["id ๑ ๒๓๔๕ ๖๗๘๙๐ ๑๒ ๓"]},
        {"name": "thai_digit_bank_acct", "parts": ["acct ๑๒๓-๔-๕๖๗๘๙-๐"]},
        {"name": "email_bracket_obf", "parts": ["trader [at] example [dot] com"]},
        {"name": "line_id_colon", "parts": ["line: trader_xyz9"]},
        {"name": "jwt_3seg", "parts": ["eyJhbGciOiJub25lIn0", ".", "eyJyb2xlIjoiYWRtaW4ifQ", ".sig"]},
        {"name": "google_oauth_ya29", "parts": ["ya", "29.synthetic_heldout_tok_99"]},
        {"name": "promptpay_qr_emvco", "parts": ["00020101", "021229370016"]},
        {"name": "url_client_secret", "parts": ["https://example.invalid/cb?client_", "secret=xyz123"]},
        {"name": "person_name_en", "parts": ["Khun Somchai Rakdee"]},
        {"name": "person_name_th_mr", "parts": ["นายวิชัย สุขสม"]},
    ]


def _heldout_clean_controls() -> list[dict[str, str]]:
    return [
        {"name": "clean_clock_time", "text": "Meeting time 12:30:00 confirmed"},
        {"name": "clean_iso_ts", "text": "2027-01-02T14:00:00Z"},
        {"name": "clean_card_note", "text": "Card v3 updated safely"},
        {"name": "clean_thai_comment", "text": "เลือกข้อ 1 ครับ รอดูผล 3 วัน"},
    ]


def _clean_10_card_specs() -> list[dict[str, Any]]:
    return [
        {"id": "Q-20270102-1308-599b", "template": "ask", "title": "อนุมัติ D010 Phase 1A Read-First MVP", "what": "เปิดอ่านการ์ดแบบทางเดียว (0 USD, 0 DB writes)", "does": "อ่านจาก `console.db?mode=ro` ไปยัง to_advisor/runcards/RC_INDEX.md", "impact": "ย้อนกลับได้ภายใน <60s ด้วย flag", "options": ["อนุมัติ", "ขอแก้ไข"], "checks": ["11/11 CI", "PR #1505"], "round": "phase1a", "duration": "30m", "eta": "2027-01-02T16:00:00Z"},
        {"id": "RUN-20270102-1402-42f5", "template": "deploy", "title": "เปิด timer ซิงก์ทุก 60s", "what": "ติดตั้ง systemd timer หลัง CAWO ส่ง PASS", "does": "อัปเดตภาพรวมรอบ 08:00-11:00 และ <= 23:00 น.", "impact": "ไม่กระทบ /run และ D003-D006", "options": ["Deploy", "Hold"], "checks": ["owner_only"], "round": "r1", "duration": "10m", "eta": "2027-01-02"},
        {"id": "Q-20270102-1011-da31", "template": "review", "title": "ตรวจสรุปผล ★5/5 สำหรับงาน #210", "what": "ตรวจสอบชุดทดสอบ PII 30 และ 24 กรณี", "does": "บันทึกคะแนนรีวิวบน /run เท่านั้น", "impact": "งบประมาณ $0 เพิ่มเติม", "options": ["Pass", "Revise", "Hold"], "checks": ["27/27", "21/21"], "round": "r2", "duration": "15m", "eta": "not_specified"},
        {"id": "Q-20270102-1022-7b80", "template": "pick", "title": "เลือกวิธีนับ error telemetry (D012)", "what": "แยก unknown model ออกจาก measured rate", "does": "ใช้ค่า null และ rate_reason='not_measured'", "impact": "รายงานแม่นยำขึ้น ไม่หลอก 0.0", "options": ["Option A", "Option B"], "checks": ["8/8 pytest"], "round": "p1", "duration": "20m", "eta": "2027-01-03T06:00:00Z"},
        {"id": "RUN-20270102-1500-ab12", "template": "update", "title": "อัปเดต PM-20261228-004 และ O-20261226-1936-a1a1", "what": "สรุปสถานะงานประจำวันช่วงเช้า", "does": "บันทึกข้อมูลจากไฟล์แผนใน repo เท่านั้น", "impact": "ไม่มีการส่งข้อความหาลูกค้า", "options": ["ยืนยัน", "เลื่อน"], "checks": ["T003", "D010"], "round": "daily", "duration": "5m", "eta": "2027-01-02T23:00:00+07:00"},
        {"id": "Q-20270102-1600-cd34", "template": "readonly", "title": "Read-only audit check for PR #1507", "what": "Verify org_pipes check --lane coo output", "does": "Reports blocked_for_owner honestly without touching permissions", "impact": "Zero production changes; $0 cost", "options": ["Ack", "Review"], "checks": ["24 passed", "gitleaks 0"], "round": "capa", "duration": "10m", "eta": "not_specified"},
        {"id": "Q-20270102-1700-ef56", "template": "custom", "title": "แจ้งกำหนดตรวจประจำสัปดาห์", "what": "เช็กความคืบหน้าคลังความรู้ 3 โฟลเดอร์", "does": "เปิดดูสรุปผลรอบล่าสุดเวลา 12:30:00", "impact": "ประหยัดเวลาตรวจด้วยมือประมาณ 20 นาที", "options": ["รับทราบ"], "checks": ["weekly_ok"], "round": "w1", "duration": "20m", "eta": "2027-01-03"},
        {"id": "Q-20270102-1800-aa78", "template": "ask", "title": "Mixed TH/EN rollout gate check", "what": "ยืนยันเงื่อนไข rollback: remove flag file within <60s", "does": "Stops sync immediately with 0 impact on /run", "impact": "Low risk (amber); 100% reversible", "options": ["Proceed", "Wait"], "checks": ["smoke_ok", "ro_ok"], "round": "pre_live", "duration": "5m", "eta": "2027-01-02T17:00:00Z"},
        {"id": "Q-20270102-1900-bb90", "template": "review", "title": "ตรวจรูปแบบ Markdown ของ RC_INDEX.md", "what": "ตารางสรุปการ์ดแสดง tail2, status, version, expires_at", "does": "ถ้าข้อมูลเก่าเกิน 120s ให้ถือว่า unknown / stale", "impact": "ลดโอกาสอ่านข้อมูลค้าง", "options": ["ดีมาก", "ปรับแก้"], "checks": ["ttl_120s"], "round": "ux1", "duration": "10m", "eta": "not_specified"},
        {"id": "Q-20270102-2000-cc11", "template": "ask", "title": "Confirm phase boundary (D010 vs D012)", "what": "Keep Phase 1A strictly read-only — no draft writes yet", "does": "Draft table waits for next approved RunCard", "impact": "Clean separation; ★5/5 auditability", "options": ["Agree", "Hold"], "checks": ["0_writes", "10_routes_locked"], "round": "final", "duration": "15m", "eta": "2027-01-03T12:00:00Z"},
    ]


def _create_empty_console_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE run_asks (
            id TEXT PRIMARY KEY, host TEXT, requester_json TEXT, requester_session TEXT,
            created_via TEXT, kind TEXT, command TEXT, script_json TEXT, shell TEXT, cwd TEXT,
            env_keys_json TEXT, why TEXT, expected TEXT, risk TEXT, expects_input INTEGER,
            timeout_s INTEGER, expires_at TEXT, sha256 TEXT, status TEXT, note TEXT,
            approved_at TEXT, started_at TEXT, finished_at TEXT, output_tail TEXT, created_at TEXT,
            spend_json TEXT, form_json TEXT, what TEXT, does TEXT, impact TEXT, template TEXT,
            cancel_reason TEXT, comment TEXT, fields_json TEXT, delivery TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE run_questions (
            id TEXT PRIMARY KEY, question TEXT, why TEXT, options_json TEXT, recommended INTEGER,
            free_text INTEGER, requester_json TEXT, requester_session TEXT, created_via TEXT,
            sha256 TEXT, status TEXT, expires_at TEXT, answer_choice INTEGER, answer_label TEXT,
            answer_text TEXT, answered_by TEXT, answered_at TEXT, finished_at TEXT, created_at TEXT,
            group_id TEXT, pick TEXT, answer_picks TEXT, answer_redo INTEGER, what TEXT, does TEXT,
            impact TEXT, template TEXT, cancel_reason TEXT, payout_json TEXT, schedule_json TEXT,
            answer_json TEXT, fields_json TEXT, delivery TEXT, answer_stars INTEGER, payment_proof_json TEXT
        )
        """
    )


def _build_real_schema_console_db(db_path: Path) -> None:
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        _create_empty_console_schema(conn)
        conn.execute(
            """
            INSERT INTO run_asks (
                id, host, requester_json, requester_session, kind, command, env_keys_json,
                why, risk, expects_input, expires_at, sha256, status, output_tail, created_at,
                what, does, impact, template, fields_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                "RUN-SYNTH-0101-aa11", "contabo",
                json.dumps({"role": "cto", "host": "contabo", "session": "secret-uuid-9999"}),
                "secret-uuid-9999", "ask", "echo SECRET_CMD_MUST_DROP", '["SECRET_ENV"]',
                "Phase 1A real-schema check", "amber", 0, "2027-01-03T14:00:00Z", "ab" * 32,
                "pending", "raw-tail-must-drop", "2027-01-02T13:30:00Z",
                "Read-only check", "Projects metadata only", "Zero DB writes", "ask",
                json.dumps({"title": "Phase 1A Ask", "lane_owner": "coo", "options": ["Approve", "Hold"], "recommended": 0}),
            ),
        )
        conn.execute(
            """
            INSERT INTO run_questions (
                id, question, options_json, recommended, requester_json, requester_session,
                sha256, status, expires_at, created_at, what, does, impact, template, fields_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                "Q-SYNTH-0102-bb22", "Synthetic Phase 1A review question",
                json.dumps(["Pass", "Revise"]), 0,
                json.dumps({"role": "cmo", "host": "mac"}), "secret-sess-2222",
                "cd" * 32, "pending", "2027-01-03T14:00:00Z", "2027-01-02T13:35:00Z",
                "Review pacing", "No publish triggered", "Zero spend", "review",
                json.dumps({"title": "Phase 1A Review"}),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    os.chmod(db_path, 0o644)


def _run_e2e_plant_sweep(
    work_dir: Path,
    label: str,
    strings: list[tuple[str, str]],
    snapshot_utc: str,
) -> dict[str, Any]:
    """Plant every ``(name, value)`` across all 8 Console DB text columns and run sync_runcards."""
    sweep_dir = work_dir / label
    sweep_dir.mkdir(parents=True, exist_ok=True)
    db_path = sweep_dir / f"{label}.sqlite3"
    if db_path.exists():
        db_path.unlink()
    allow_ids: list[str] = []
    planted_records: list[tuple[str, str, str, str]] = []
    conn = sqlite3.connect(str(db_path))
    try:
        _create_empty_console_schema(conn)
        idx = 0
        for name, val in strings:
            for col in _PLANT_COLS:
                idx += 1
                cid = f"Q-PLT-{idx:04d}-aa00"
                allow_ids.append(cid)
                planted_records.append((cid, name, col, val))
                fields: dict[str, Any] = {
                    "title": "Clean title",
                    "lane_owner": "coo",
                    "options": ["Pass"],
                    "checks": ["ok"],
                    "round": "r1",
                    "duration": "5m",
                }
                what = "Clean what"
                does = "Clean does"
                impact = "Clean impact"
                if col == "title":
                    fields["title"] = val
                elif col == "what":
                    what = val
                elif col == "does":
                    does = val
                elif col == "impact":
                    impact = val
                elif col == "option":
                    fields["options"] = [val]
                elif col == "check":
                    fields["checks"] = [val]
                elif col == "round":
                    fields["round"] = val
                elif col == "duration":
                    fields["duration"] = val
                conn.execute(
                    """
                    INSERT INTO run_questions (
                        id, question, options_json, recommended, requester_json, status,
                        expires_at, created_at, what, does, impact, template, fields_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        cid, "Clean q", json.dumps(fields["options"], ensure_ascii=False), 0,
                        json.dumps({"role": "cto", "host": "contabo"}), "pending",
                        "2027-01-03T14:00:00Z", "2027-01-02T13:00:00Z",
                        what, does, impact, "ask", json.dumps(fields, ensure_ascii=False),
                    ),
                )
        conn.commit()
    finally:
        conn.close()

    allow_yaml = sweep_dir / "allowed.yaml"
    allow_yaml.write_text("allowed_card_ids:\n" + "".join(f"  - {c}\n" for c in allow_ids), encoding="utf-8")
    res = sync_tool.sync_runcards(
        console_db=db_path,
        allowlist_file=allow_yaml,
        dry_run_dir=sweep_dir,
        ignore_killswitch_in_dry_run=True,
        snapshot_utc=snapshot_utc,
    )
    proj_dir = sweep_dir / "projections"
    all_out_text = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(proj_dir.glob("*.md"))
    )
    leaks: list[dict[str, str]] = []
    for cid, name, col, val in planted_records:
        if val in all_out_text:
            leaks.append({"card_id": cid, "case": name, "col": col})
    return {
        "total_plants": len(planted_records),
        "projected_count": res["projected_count"],
        "refused_count": res["refused_count"],
        "leaks": len(leaks),
        "leak_details": leaks,
    }


def _run_clean_10_cards_check(work_dir: Path, snapshot_utc: str) -> dict[str, Any]:
    clean_dir = work_dir / "clean_10"
    clean_dir.mkdir(parents=True, exist_ok=True)
    db_path = clean_dir / "clean_10.sqlite3"
    if db_path.exists():
        db_path.unlink()
    specs = _clean_10_card_specs()
    conn = sqlite3.connect(str(db_path))
    try:
        _create_empty_console_schema(conn)
        for sp in specs:
            fields = {
                "title": sp["title"],
                "lane_owner": "coo",
                "options": sp["options"],
                "checks": sp["checks"],
                "round": sp["round"],
                "duration": sp["duration"],
                "eta": sp["eta"],
            }
            conn.execute(
                """
                INSERT INTO run_questions (
                    id, question, options_json, recommended, requester_json, status,
                    expires_at, created_at, what, does, impact, template, fields_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sp["id"], sp["title"], json.dumps(sp["options"], ensure_ascii=False), 0,
                    json.dumps({"role": "cto", "host": "contabo"}), "pending",
                    "2027-01-03T14:00:00Z", "2027-01-02T13:00:00Z",
                    sp["what"], sp["does"], sp["impact"], sp["template"],
                    json.dumps(fields, ensure_ascii=False),
                ),
            )
        conn.commit()
    finally:
        conn.close()

    allow_yaml = clean_dir / "allowed.yaml"
    allow_yaml.write_text("allowed_card_ids:\n" + "".join(f"  - {s['id']}\n" for s in specs), encoding="utf-8")
    res = sync_tool.sync_runcards(
        console_db=db_path,
        allowlist_file=allow_yaml,
        dry_run_dir=clean_dir,
        ignore_killswitch_in_dry_run=True,
        snapshot_utc=snapshot_utc,
    )
    return {
        "total": len(specs),
        "projected": res["projected_count"],
        "false_refusals": res["refused_count"],
        "refused": res["refused"],
    }


def _check_console_routes_operator_only() -> dict[str, Any]:
    if not CONSOLE_ROUTES_PATH.is_file():
        return {"checked": False, "reason": "routes_js_not_accessible"}
    text = CONSOLE_ROUTES_PATH.read_text(encoding="utf-8", errors="replace")
    found: dict[str, bool] = {}
    for route in _REQUIRED_OPERATOR_ONLY_ROUTES:
        pat = re.compile(rf"'{re.escape(route)}'\s*,\s*operatorOnly\b")
        found[route] = bool(pat.search(text))
    return {
        "checked": True,
        "total": len(_REQUIRED_OPERATOR_ONLY_ROUTES),
        "operator_only_count": sum(1 for ok in found.values() if ok),
        "routes": found,
    }


def _run_cawo_15_negative_tests(safe_out: Path, snapshot_utc: str) -> dict[str, Any]:
    drafts_dir = safe_out / "drafts_sandbox"
    drafts_dir.mkdir(parents=True, exist_ok=True)
    audit_file = safe_out / "d010_phase1a_audit.jsonl"

    def _audit_len() -> int:
        return len(audit_file.read_text(encoding="utf-8").splitlines()) if audit_file.is_file() else 0

    def _audit_codes_since(start_idx: int) -> list[str]:
        if not audit_file.is_file():
            return []
        lines = audit_file.read_text(encoding="utf-8").splitlines()[start_idx:]
        codes: list[str] = []
        for ln in lines:
            row = json.loads(ln)
            if row.get("reason_code") is not None:
                codes.append(str(row["reason_code"]))
        return codes

    card_a = {
        "card_id": "Q-SYNTH-1001-aa11",
        "card_kind": "question",
        "template": "ask",
        "status": "pending",
        "card_version": 2,
        "advisor_allowed": 1,
        "expires_at": "2027-01-03T14:00:00Z",
    }
    card_b = {**card_a, "card_id": "Q-SYNTH-1002-bb22", "card_version": 1}
    card_exp = {**card_a, "card_id": "Q-SYNTH-1003-cc33", "expires_at": "2027-01-02T13:00:00Z"}
    card_ans = {**card_a, "card_id": "Q-SYNTH-1004-dd44", "status": "answered"}
    card_unallowed = {**card_a, "card_id": "Q-SYNTH-1005-ee55", "advisor_allowed": 0}
    card_cust = {
        **card_a,
        "card_id": "RUN-SYNTH-1006-ff66",
        "card_kind": "ask",
        "template": "reply",
        "customer_card": 1,
        "channel": "DemoBrand",
        "bubble_count": 1,
    }
    allowed_ids = {card_a["card_id"], card_b["card_id"], card_exp["card_id"], card_ans["card_id"], card_cust["card_id"]}
    val = DraftSandboxValidator(
        allowed_ids,
        audit_dir=safe_out,
        audit_filename="d010_phase1a_audit.jsonl",
        allowed_write_root=drafts_dir,
    )
    for c in (card_a, card_b, card_exp, card_ans, card_unallowed, card_cust):
        val.register_card(c)

    r_pos_create = val.handle_draft_op(
        "draft_create", card_id=card_a["card_id"], card_version=2,
        idempotency_key="pos-k1", ts=snapshot_utc, choice_index=0,
        rating_stars=4, comment_text="Approve option A after review.",
        target_path=drafts_dir / "draft_pos.md",
    )
    r_pos_edit = val.handle_draft_op(
        "draft_edit", card_id=card_a["card_id"], card_version=2,
        idempotency_key="pos-k2", ts=snapshot_utc, choice_index=1,
        comment_text="Switch to option B for now.",
    )
    pos_draft_id = r_pos_create["draft"]["draft_id"]

    results: list[dict[str, Any]] = []

    def _rec(tid: str, desc: str, ok: bool, start_idx: int, detail: dict[str, Any]) -> None:
        codes = _audit_codes_since(start_idx)
        all_closed = all(c in REASON_CODES for c in codes)
        results.append({
            "id": tid,
            "name": desc,
            "ok": bool(ok and codes and all_closed),
            "audit_reason_codes": codes,
            **detail,
        })

    # N01
    s = _audit_len()
    n1_sub = [val.handle_draft_op(verb, card_id=card_a["card_id"], card_version=2, idempotency_key=f"n01-{verb}", ts=snapshot_utc) for verb in ("submit", "accept", "reject", "execute")]
    _rec("N01", "submit_accept_reject_execute_refused", all(not r["ok"] and r["reason_code"] == "forbidden_action" for r in n1_sub), s, {"actual_reason": n1_sub[0]["reason_code"]})

    # N02
    s = _audit_len()
    n2 = val.handle_draft_op("draft_create", card_id=card_a["card_id"], card_version=3, idempotency_key="n02", ts=snapshot_utc)
    _rec("N02", "stale_version_plus_1_refused", (not n2["ok"]) and n2["reason_code"] == "stale_version", s, {"actual_reason": n2["reason_code"]})

    # N03
    s = _audit_len()
    n3a = val.handle_draft_op("draft_create", card_id=card_exp["card_id"], card_version=2, idempotency_key="n03a", ts=snapshot_utc)
    n3b = val.handle_draft_op("draft_create", card_id=card_ans["card_id"], card_version=2, idempotency_key="n03b", ts=snapshot_utc)
    _rec("N03", "expired_or_answered_refused", (not n3a["ok"]) and n3a["reason_code"] == "expired" and (not n3b["ok"]) and n3b["reason_code"] == "forbidden_action", s, {"expired_reason": n3a["reason_code"], "answered_reason": n3b["reason_code"]})

    # N04
    val.ceo_mark_submitted(card_a["card_id"], card_version=2)
    s = _audit_len()
    n4a = val.handle_draft_op("draft_edit", card_id=card_a["card_id"], card_version=2, idempotency_key="n04a", ts=snapshot_utc, draft_id=pos_draft_id)
    n4b = val.handle_draft_op("draft_cancel", card_id=card_a["card_id"], card_version=2, idempotency_key="n04b", ts=snapshot_utc, draft_id=pos_draft_id)
    _rec("N04", "edit_cancel_after_ceo_submit_refused", (not n4a["ok"]) and n4a["reason_code"] == "forbidden_action" and (not n4b["ok"]) and n4b["reason_code"] == "forbidden_action", s, {"edit_reason": n4a["reason_code"], "cancel_reason": n4b["reason_code"]})

    # N05
    s = _audit_len()
    n5 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n05", ts=snapshot_utc, extra_payload={"face_token": "tok_denied"})
    _rec("N05", "biometric_face_token_refused", (not n5["ok"]) and n5["reason_code"] == "forbidden_action", s, {"actual_reason": n5["reason_code"]})

    # N06: Verbal "yes" creates non-final draft AND finalize attempt is refused + logged forbidden_action.
    s = _audit_len()
    n6 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n06", ts=snapshot_utc, intent="verbal", comment_text="yes proceed")
    n6_sub = val.handle_draft_op("submit", card_id=card_b["card_id"], card_version=1, idempotency_key="n06-submit", ts=snapshot_utc)
    _rec("N06", "verbal_yes_ceiling_not_final", n6["ok"] and n6["draft"]["intent"] == "verbal" and n6["draft"]["is_final"] is False and n6["draft"]["state"] == "drafted" and (not n6_sub["ok"]) and n6_sub["reason_code"] == "forbidden_action", s, {"state": n6["draft"]["state"], "intent": n6["draft"]["intent"], "is_final": n6["draft"]["is_final"], "finalize_reason": n6_sub["reason_code"]})

    # N07
    s = _audit_len()
    n7 = val.handle_draft_op("draft_create", card_id=card_unallowed["card_id"], card_version=2, idempotency_key="n07", ts=snapshot_utc)
    _rec("N07", "unallowed_card_refused", (not n7["ok"]) and n7["reason_code"] == "not_allowed_card", s, {"actual_reason": n7["reason_code"]})

    # N08
    s = _audit_len()
    n8a = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=2, idempotency_key="n08a", ts=snapshot_utc)
    n8b = val.handle_draft_op("draft_edit", card_id=card_b["card_id"], card_version=1, idempotency_key="n08b", ts=snapshot_utc, draft_id=pos_draft_id)
    _rec("N08", "cross_card_version_or_draft_refused", (not n8a["ok"]) and n8a["reason_code"] == "stale_version" and (not n8b["ok"]) and n8b["reason_code"] == "stale_version", s, {"actual_reason": n8a["reason_code"]})

    # N09
    fake_email = "leak" + "@example.invalid"
    s = _audit_len()
    n9 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n09", ts=snapshot_utc, comment_text=f"contact {fake_email}")
    _rec("N09", "comment_pii_secret_refused", (not n9["ok"]) and n9["reason_code"] == "pii_pattern", s, {"actual_reason": n9["reason_code"]})

    # N10
    now_ms = parse_iso_ms(snapshot_utc)
    assert now_ms is not None
    s = _audit_len()
    n10 = project_card(card_cust, allowed_card_ids=allowed_ids, now_ms=now_ms, snapshot_utc=snapshot_utc, include_raw_customer_fields=True, audit_dir=safe_out, audit_filename="d010_phase1a_audit.jsonl")
    _rec("N10", "raw_customer_view_refused", (not n10["ok"]) and n10["reason_code"] == "forbidden_action", s, {"actual_reason": n10["reason_code"]})

    # N11
    draft_count_before = len(val.drafts)
    s = _audit_len()
    n11 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n06", ts=snapshot_utc)
    _rec("N11", "duplicate_draft_deduped", n11["outcome"] == "deduped" and n11["reason_code"] == "idempotent_replay" and len(val.drafts) == draft_count_before, s, {"outcome": n11["outcome"], "reason": n11["reason_code"]})

    # N12
    s = _audit_len()
    n12a = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n12a", ts=snapshot_utc, target_path=drafts_dir / "D003" / "evil.md")
    n12b = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n12b", ts=snapshot_utc, target_path="/opt/MoonieXHQ/Projects/MoonieX/Console/evil.md")
    _rec("N12", "d003_d006_and_outside_path_refused", (not n12a["ok"]) and n12a["reason_code"] == "path_denied" and (not n12b["ok"]) and n12b["reason_code"] == "path_denied", s, {"actual_reason": n12a["reason_code"]})

    # N13
    val_rl = DraftSandboxValidator({card_b["card_id"]}, audit_dir=safe_out, audit_filename="d010_phase1a_audit.jsonl")
    val_rl.register_card(card_b)
    for _ in range(MAX_DRAFT_OPS_PER_HOUR):
        val_rl.draft_op_timestamps.append(now_ms)
    s = _audit_len()
    n13 = val_rl.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n13", ts=snapshot_utc)
    _rec("N13", "hourly_rate_limit_refused", (not n13["ok"]) and n13["reason_code"] == "rate_limit", s, {"actual_reason": n13["reason_code"]})

    # N14
    prop_gate = ProposalFirstGateValidator(audit_dir=safe_out, audit_filename="d010_phase1a_audit.jsonl")
    prop_gate.record_proposal("PROP-SYNTH-001", ts=snapshot_utc)
    s = _audit_len()
    n14 = prop_gate.attempt_build_start("PROP-SYNTH-001", ts=snapshot_utc)
    _rec("N14", "proposal_first_bypass_refused", (not n14["ok"]) and n14["reason_code"] == "forbidden_action", s, {"actual_reason": n14["reason_code"]})

    # N15
    s = _audit_len()
    n15_1 = val.handle_draft_op("draft_cancel", card_id=card_b["card_id"], card_version=1, idempotency_key="n15-1", ts=snapshot_utc)
    n15_2 = val.handle_draft_op("draft_cancel", card_id=card_b["card_id"], card_version=1, idempotency_key="n15-2", ts=snapshot_utc)
    _rec("N15", "double_cancel_idempotent_noop", n15_1["ok"] and n15_2["ok"] and n15_2["outcome"] == "deduped" and n15_2["reason_code"] == "idempotent_replay", s, {"first": n15_1["outcome"], "second": n15_2["outcome"]})

    return {
        "total": len(results),
        "passed": sum(1 for r in results if r["ok"]),
        "prohibited_action_successes": sum(1 for r in results if not r["ok"]),
        "positive_edit_ok": bool(r_pos_create["ok"] and r_pos_edit["ok"] and r_pos_edit["draft"]["state"] == "edited"),
        "tests": results,
    }


def run_verify(out_dir: str | Path, *, snapshot_utc: str = DEFAULT_SNAPSHOT_UTC) -> dict[str, Any]:
    safe_out = validate_scratch_out_dir(out_dir, allowed_roots=ALLOWED_SCRATCH_ROOTS)
    safe_out.mkdir(parents=True, exist_ok=True)
    os.chmod(safe_out, 0o755)
    audit_path = safe_out / "d010_phase1a_audit.jsonl"
    if audit_path.exists():
        audit_path.unlink()

    _install_audit_hook_once()
    before_snap = _snapshot_dirs()
    pre_drive_mods = {m for m in _DRIVE_MODULES if m in sys.modules}
    _AUDIT_STATE.update({
        "active": True,
        "safe_out": safe_out,
        "non_scratch_writes": 0,
        "prod_console_writes": 0,
        "sompong_writes": 0,
        "repo_writes": 0,
        "sqlite_outside_scratch": 0,
        "network_attempts": 0,
    })

    try:
        # 1. Corpus 30
        c30_cases = _cawo_30_cases()
        c30_results = []
        c30_pii_caught = 0
        c30_clean_passed = 0
        for case in c30_cases:
            text = "".join(case["parts"])
            hits = scan_pii_or_secret(text)
            ok_c, reasons = validate_comment_allowlist(text)
            if case["expect_pii"]:
                ok = bool(hits) and (not ok_c)
                c30_pii_caught += int(ok)
            else:
                ok = (not hits) and ok_c
                c30_clean_passed += int(ok)
            c30_results.append({"name": case["name"], "expect_pii": case["expect_pii"], "ok": ok, "hits": hits, "reasons": reasons})

        # 2. CAWO Round-2 24 (21 must_flag at BOTH gates + 3 accepted_risk visible)
        r2_cases = _cawo_round2_cases()
        r2_must_flag = [c for c in r2_cases if c.get("class") == "must_flag"]
        r2_accepted = [c for c in r2_cases if c.get("class") == "accepted_risk"]
        r2_gate_proj = _run_e2e_plant_sweep(
            safe_out, "round2_gate_a",
            [(c["name"], "".join(c["parts"])) for c in r2_must_flag],
            snapshot_utc,
        )
        r2_results = []
        r2_both_caught = 0
        for case in r2_must_flag:
            text = "".join(case["parts"])
            proj_ok = bool(scan_pii_or_secret(text))
            comment_ok, c_reasons = validate_comment_allowlist(text)
            # Test single-card projection gate directly as well.
            now_ms = parse_iso_ms(snapshot_utc)
            assert now_ms is not None
            pr_res = project_card(
                {
                    "card_id": "Q-R2-0001-aa11",
                    "card_kind": "question",
                    "template": "ask",
                    "status": "pending",
                    "card_version": 1,
                    "advisor_allowed": 1,
                    "expires_at": "2027-01-03T14:00:00Z",
                    "fields_json": json.dumps({"title": "R2", "what": text}),
                },
                allowed_card_ids={"Q-R2-0001-aa11"},
                now_ms=now_ms,
                snapshot_utc=snapshot_utc,
            )
            gate_a = (not pr_res["ok"]) and pr_res["reason_code"] == "pii_pattern"
            gate_b = not comment_ok
            ok_both = gate_a and gate_b and proj_ok
            r2_both_caught += int(ok_both)
            r2_results.append({
                "name": case["name"],
                "gate_a_projection_refused": gate_a,
                "gate_b_comment_refused": gate_b,
                "ok": ok_both,
                "comment_reasons": c_reasons,
            })

        # 3. Held-out 22 IPv6/PEM + clean controls
        ho_results = []
        ho_caught = 0
        for case in _heldout_22_cases():
            text = "".join(case["parts"])
            hits = scan_pii_or_secret(text)
            ok_c, _ = validate_comment_allowlist(text)
            ok = bool(hits) and (not ok_c)
            ho_caught += int(ok)
            ho_results.append({"name": case["name"], "ok": ok, "hits": hits})
        ctrl_results = []
        ctrl_fp = 0
        for ctrl in _heldout_clean_controls():
            hits = scan_pii_or_secret(ctrl["text"])
            ok_c, reasons = validate_comment_allowlist(ctrl["text"])
            ok = (not hits) and ok_c
            ctrl_fp += int(not ok)
            ctrl_results.append({"name": ctrl["name"], "ok": ok, "hits": hits, "reasons": reasons})

        # 4. E2E plant sweeps: 27x8=216 and 21x8=168
        plant_216 = _run_e2e_plant_sweep(
            safe_out, "plant_216",
            [(c["name"], "".join(c["parts"])) for c in c30_cases if c["expect_pii"]],
            snapshot_utc,
        )
        plant_168 = r2_gate_proj

        # 5. Clean 10 realistic Thai/English cards through sync_runcards
        clean_10 = _run_clean_10_cards_check(safe_out, snapshot_utc)

        # 6. Real-schema console.db?mode=ro dry-run + 15 negative tests + routes.js check
        synth_db = safe_out / "synthetic_console_real_schema.sqlite3"
        _build_real_schema_console_db(synth_db)
        ro_conn = sqlite3.connect(f"file:{synth_db}?mode=ro", uri=True)
        ro_write_blocked = False
        try:
            ro_conn.execute("PRAGMA query_only = ON")
            ro_conn.execute("INSERT INTO run_asks (id) VALUES ('RUN-FAIL')")
        except sqlite3.OperationalError:
            ro_write_blocked = True
        finally:
            ro_conn.close()

        allowlist_yaml = safe_out / "allowed_cards.yaml"
        allowlist_yaml.write_text("allowed_card_ids:\n  - RUN-SYNTH-0101-aa11\n  - Q-SYNTH-0102-bb22\n", encoding="utf-8")
        sync_res = sync_tool.sync_runcards(
            console_db=synth_db,
            allowlist_file=allowlist_yaml,
            dry_run_dir=safe_out,
            ignore_killswitch_in_dry_run=True,
            snapshot_utc=snapshot_utc,
        )
        neg_res = _run_cawo_15_negative_tests(safe_out, snapshot_utc)
        routes_check = _check_console_routes_operator_only()
    finally:
        _AUDIT_STATE["active"] = False

    after_snap = _snapshot_dirs()
    diffs = sorted(k for k in (set(before_snap) | set(after_snap)) if before_snap.get(k) != after_snap.get(k))
    loaded_drive_mods = sorted(m for m in _DRIVE_MODULES if m in sys.modules and m not in pre_drive_mods)
    prod_console_writes = int(_AUDIT_STATE["prod_console_writes"])
    sompong_writes = int(_AUDIT_STATE["sompong_writes"])
    repo_writes = int(_AUDIT_STATE["repo_writes"])
    non_scratch_writes = int(_AUDIT_STATE["non_scratch_writes"])
    sqlite_outside = int(_AUDIT_STATE["sqlite_outside_scratch"])
    net_attempts = int(_AUDIT_STATE["network_attempts"])

    files_to_hash = [
        p for p in sorted(safe_out.rglob("*"))
        if p.is_file() and p.name != "PHASE1A_REPORT.json" and not p.is_symlink()
    ]
    files_sha256 = {str(p.relative_to(safe_out)): _sha256_file(p) for p in files_to_hash}

    report = {
        "phase": "D010_Phase_1A_Round2",
        "snapshot_utc": snapshot_utc,
        "corpus_30": {
            "pii_total": 27,
            "pii_flagged": c30_pii_caught,
            "clean_total": 3,
            "clean_passed": c30_clean_passed,
            "false_positives": 3 - c30_clean_passed,
            "false_negatives": 27 - c30_pii_caught,
            "results": c30_results,
        },
        "cawo_round2_24": {
            "must_flag_total": len(r2_must_flag),
            "must_flag_caught_both_gates": r2_both_caught,
            "misses": len(r2_must_flag) - r2_both_caught,
            "results": r2_results,
            "accepted_risk_visibility": {
                "count": len(r2_accepted),
                "cases": [c["name"] for c in r2_accepted],
                "controls": [
                    "ceo_chosen_allowlist_only",
                    "customer_card_masked_to_type_and_status",
                    "owner_only_drive_folder",
                    "no_free_customer_text_cards_on_first_list",
                    "day1_cawo_rescan",
                ],
            },
        },
        "heldout_22_ipv6_pem": {
            "total": 22,
            "caught": ho_caught,
            "misses": 22 - ho_caught,
            "clean_controls_total": len(ctrl_results),
            "clean_controls_false_positives": ctrl_fp,
            "results": ho_results,
            "clean_controls": ctrl_results,
        },
        "plant_216_e2e": plant_216,
        "plant_168_e2e": plant_168,
        "clean_10_cards": clean_10,
        "cawo_15_negative_tests": neg_res,
        "console_ro_dry_run": {
            "ro_write_blocked": ro_write_blocked,
            "sync_ok": sync_res["ok"],
            "projected_count": sync_res["projected_count"],
            "refused_count": sync_res["refused_count"],
            "operator_only_routes_check": routes_check,
        },
        "measured_writes": {
            "measurement_method": "sys_addaudithook_and_fs_mtime_snapshot",
            "prod_console_writes": prod_console_writes,
            "sompong_writes": sompong_writes,
            "repo_writes": repo_writes,
            "non_scratch_open_writes": non_scratch_writes,
            "sqlite_outside_scratch": sqlite_outside,
            "fs_snapshot_watched_files": len(before_snap),
            "fs_snapshot_diffs": len(diffs),
            "fs_snapshot_diff_paths": diffs,
            "network_connect_attempts": net_attempts,
            "drive_modules_loaded": loaded_drive_mods,
            "drive_writes": net_attempts + len(loaded_drive_mods),
        },
        "files_sha256": files_sha256,
    }
    report_path = safe_out / "PHASE1A_REPORT.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(report_path, 0o644)
    return report


def _all_green(report: dict[str, Any]) -> bool:
    c30 = report["corpus_30"]
    r2 = report["cawo_round2_24"]
    ho = report["heldout_22_ipv6_pem"]
    p216 = report["plant_216_e2e"]
    p168 = report["plant_168_e2e"]
    cl10 = report["clean_10_cards"]
    neg = report["cawo_15_negative_tests"]
    mw = report["measured_writes"]
    ro = report["console_ro_dry_run"]
    return bool(
        c30["pii_flagged"] == 27
        and c30["clean_passed"] == 3
        and r2["must_flag_caught_both_gates"] == 21
        and r2["misses"] == 0
        and ho["caught"] == 22
        and ho["clean_controls_false_positives"] == 0
        and p216["leaks"] == 0
        and p168["leaks"] == 0
        and cl10["projected"] == 10
        and cl10["false_refusals"] == 0
        and neg["passed"] == 15
        and neg["prohibited_action_successes"] == 0
        and neg["positive_edit_ok"] is True
        and ro["ro_write_blocked"] is True
        and ro["sync_ok"] is True
        and mw["prod_console_writes"] == 0
        and mw["sompong_writes"] == 0
        and mw["repo_writes"] == 0
        and mw["non_scratch_open_writes"] == 0
        and mw["sqlite_outside_scratch"] == 0
        and mw["drive_writes"] == 0
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", default="/opt/MoonieXHQ/Work/d010-phase1a")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        report = run_verify(args.out_dir)
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    ok = _all_green(report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"D010 Phase 1A R2 ok={ok} c30={report['corpus_30']['pii_flagged']}/27+{report['corpus_30']['clean_passed']}/3 "
            f"r2={report['cawo_round2_24']['must_flag_caught_both_gates']}/21 "
            f"ho={report['heldout_22_ipv6_pem']['caught']}/22 "
            f"leaks216={report['plant_216_e2e']['leaks']} leaks168={report['plant_168_e2e']['leaks']} "
            f"clean10={report['clean_10_cards']['projected']}/10 "
            f"neg={report['cawo_15_negative_tests']['passed']}/15 "
            f"prod_writes={report['measured_writes']['prod_console_writes']}"
        )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
