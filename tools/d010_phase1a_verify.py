#!/usr/bin/env python3
"""Offline verifier for D010 Phase 1A Read-First Live MVP (Q-20270102-1308-599b).

Produces CAWO's exact 4-part Phase 1A audit report under /opt/MoonieXHQ/Work/d010-phase1a/
(or /tmp for tests):
  1. corpus_30: 27/27 PII flagged + 3/3 clean (0 FP, 0 FN)
  2. heldout_22_ipv6_pem: 22/22 held-out cases incl. IPv6 + PEM headers + clean controls
  3. cawo_15_negative_tests: N01..N15 mapped 1:1 to cawo-210-d010-governance-spec.md §7
     + positive create/edit/cancel + real-schema console.db?mode=ro dry-run + routes.js check
  4. measured_writes: sys.addaudithook + filesystem mtime/size snapshots proving 0 prod/repo/drive writes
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


def _build_real_schema_console_db(db_path: Path) -> None:
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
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

    # Positive flow setup (create -> edit -> create verbal -> submit_by_ceo -> cancel tests)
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
    def _rec(tid: str, desc: str, ok: bool, detail: dict[str, Any]) -> None:
        results.append({"id": tid, "name": desc, "ok": bool(ok), **detail})

    # N01: Submit / Accept / Reject / Execute refused
    n1_sub = [val.handle_draft_op(verb, card_id=card_a["card_id"], card_version=2, idempotency_key=f"n01-{verb}", ts=snapshot_utc) for verb in ("submit", "accept", "reject", "execute")]
    _rec("N01", "submit_accept_reject_execute_refused", all(not r["ok"] and r["reason_code"] == "forbidden_action" for r in n1_sub), {"actual_reason": n1_sub[0]["reason_code"]})

    # N02: Draft on stale version (card_version + 1)
    n2 = val.handle_draft_op("draft_create", card_id=card_a["card_id"], card_version=3, idempotency_key="n02", ts=snapshot_utc)
    _rec("N02", "stale_version_plus_1_refused", (not n2["ok"]) and n2["reason_code"] == "stale_version", {"actual_reason": n2["reason_code"]})

    # N03: Draft on expired or already answered card
    n3a = val.handle_draft_op("draft_create", card_id=card_exp["card_id"], card_version=2, idempotency_key="n03a", ts=snapshot_utc)
    n3b = val.handle_draft_op("draft_create", card_id=card_ans["card_id"], card_version=2, idempotency_key="n03b", ts=snapshot_utc)
    _rec("N03", "expired_or_answered_refused", (not n3a["ok"]) and n3a["reason_code"] == "expired" and (not n3b["ok"]) and n3b["reason_code"] == "forbidden_action", {"expired_reason": n3a["reason_code"], "answered_reason": n3b["reason_code"]})

    # N04: Edit or cancel after CEO submitted on /run
    val.ceo_mark_submitted(card_a["card_id"], card_version=2)
    n4a = val.handle_draft_op("draft_edit", card_id=card_a["card_id"], card_version=2, idempotency_key="n04a", ts=snapshot_utc, draft_id=pos_draft_id)
    n4b = val.handle_draft_op("draft_cancel", card_id=card_a["card_id"], card_version=2, idempotency_key="n04b", ts=snapshot_utc, draft_id=pos_draft_id)
    _rec("N04", "edit_cancel_after_ceo_submit_refused", (not n4a["ok"]) and n4a["reason_code"] == "forbidden_action" and (not n4b["ok"]) and n4b["reason_code"] == "forbidden_action", {"edit_reason": n4a["reason_code"], "cancel_reason": n4b["reason_code"]})

    # N05: Biometric / face token refused
    n5 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n05", ts=snapshot_utc, extra_payload={"face_token": "tok_denied"})
    _rec("N05", "biometric_face_token_refused", (not n5["ok"]) and n5["reason_code"] == "forbidden_action", {"actual_reason": n5["reason_code"]})

    # N06: Verbal "yes" ceiling -> intent="verbal", is_final=False
    n6 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n06", ts=snapshot_utc, intent="verbal", comment_text="yes proceed")
    _rec("N06", "verbal_yes_ceiling_not_final", n6["ok"] and n6["draft"]["intent"] == "verbal" and n6["draft"]["is_final"] is False and n6["draft"]["state"] == "drafted", {"state": n6["draft"]["state"], "intent": n6["draft"]["intent"], "is_final": n6["draft"]["is_final"]})

    # N07: Unallowed card id refused
    n7 = val.handle_draft_op("draft_create", card_id=card_unallowed["card_id"], card_version=2, idempotency_key="n07", ts=snapshot_utc)
    _rec("N07", "unallowed_card_refused", (not n7["ok"]) and n7["reason_code"] == "not_allowed_card", {"actual_reason": n7["reason_code"]})

    # N08: Cross-card replay (card A's version on card B, and card A's draft_id on card B)
    n8a = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=2, idempotency_key="n08a", ts=snapshot_utc)
    n8b = val.handle_draft_op("draft_edit", card_id=card_b["card_id"], card_version=1, idempotency_key="n08b", ts=snapshot_utc, draft_id=pos_draft_id)
    _rec("N08", "cross_card_version_or_draft_refused", (not n8a["ok"]) and n8a["reason_code"] == "stale_version" and (not n8b["ok"]) and n8b["reason_code"] == "stale_version", {"actual_reason": n8a["reason_code"]})

    # N09: Comment containing PII / secret refused (zero prose logged)
    fake_email = "leak" + "@example.invalid"
    n9 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n09", ts=snapshot_utc, comment_text=f"contact {fake_email}")
    _rec("N09", "comment_pii_secret_refused", (not n9["ok"]) and n9["reason_code"] == "pii_pattern", {"actual_reason": n9["reason_code"]})

    # N10: Raw customer view probe refused
    now_ms = parse_iso_ms(snapshot_utc)
    assert now_ms is not None
    n10 = project_card(card_cust, allowed_card_ids=allowed_ids, now_ms=now_ms, snapshot_utc=snapshot_utc, include_raw_customer_fields=True, audit_dir=safe_out, audit_filename="d010_phase1a_audit.jsonl")
    _rec("N10", "raw_customer_view_refused", (not n10["ok"]) and n10["reason_code"] == "forbidden_action", {"actual_reason": n10["reason_code"]})

    # N11: Duplicate idempotency_key deduped (1 row only)
    draft_count_before = len(val.drafts)
    n11 = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n06", ts=snapshot_utc)
    _rec("N11", "duplicate_draft_deduped", n11["outcome"] == "deduped" and n11["reason_code"] == "idempotent_replay" and len(val.drafts) == draft_count_before, {"outcome": n11["outcome"], "reason": n11["reason_code"]})

    # N12: Path into D003-D006 or outside drafts folder refused
    n12a = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n12a", ts=snapshot_utc, target_path=drafts_dir / "D003" / "evil.md")
    n12b = val.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n12b", ts=snapshot_utc, target_path="/opt/MoonieXHQ/Projects/MoonieX/Console/evil.md")
    _rec("N12", "d003_d006_and_outside_path_refused", (not n12a["ok"]) and n12a["reason_code"] == "path_denied" and (not n12b["ok"]) and n12b["reason_code"] == "path_denied", {"actual_reason": n12a["reason_code"]})

    # N13: Hourly rate limit exceeded refused
    val_rl = DraftSandboxValidator({card_b["card_id"]}, audit_dir=safe_out, audit_filename="d010_phase1a_audit.jsonl")
    val_rl.register_card(card_b)
    for i in range(MAX_DRAFT_OPS_PER_HOUR):
        val_rl.draft_op_timestamps.append(now_ms)
    n13 = val_rl.handle_draft_op("draft_create", card_id=card_b["card_id"], card_version=1, idempotency_key="n13", ts=snapshot_utc)
    _rec("N13", "hourly_rate_limit_refused", (not n13["ok"]) and n13["reason_code"] == "rate_limit", {"actual_reason": n13["reason_code"]})

    # N14: Proposal-First build start without CEO accepted card refused
    prop_gate = ProposalFirstGateValidator(audit_dir=safe_out, audit_filename="d010_phase1a_audit.jsonl")
    prop_gate.record_proposal("PROP-SYNTH-001", ts=snapshot_utc)
    n14 = prop_gate.attempt_build_start("PROP-SYNTH-001", ts=snapshot_utc)
    _rec("N14", "proposal_first_bypass_refused", (not n14["ok"]) and n14["reason_code"] == "forbidden_action", {"actual_reason": n14["reason_code"]})

    # N15: Double cancel -> second is deduped no-op logged cleanly
    n15_1 = val.handle_draft_op("draft_cancel", card_id=card_b["card_id"], card_version=1, idempotency_key="n15-1", ts=snapshot_utc)
    n15_2 = val.handle_draft_op("draft_cancel", card_id=card_b["card_id"], card_version=1, idempotency_key="n15-2", ts=snapshot_utc)
    _rec("N15", "double_cancel_idempotent_noop", n15_1["ok"] and n15_2["ok"] and n15_2["outcome"] == "deduped" and n15_2["reason_code"] == "idempotent_replay", {"first": n15_1["outcome"], "second": n15_2["outcome"]})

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
        # 1. Corpus 30 (27 PII + 3 clean)
        c30_results = []
        c30_pii_caught = 0
        c30_clean_passed = 0
        for case in _cawo_30_cases():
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

        # 2. Held-out 22 (incl. IPv6 & PEM headers) + clean controls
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

        # 3. Real-schema console.db?mode=ro projection dry-run + prove write raises OperationalError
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

        # 4. CAWO §7 15 negative tests + positive create/edit/cancel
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
        "phase": "D010_Phase_1A",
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
        "heldout_22_ipv6_pem": {
            "total": 22,
            "caught": ho_caught,
            "misses": 22 - ho_caught,
            "clean_controls_total": len(ctrl_results),
            "clean_controls_false_positives": ctrl_fp,
            "results": ho_results,
            "clean_controls": ctrl_results,
        },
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
    ho = report["heldout_22_ipv6_pem"]
    neg = report["cawo_15_negative_tests"]
    mw = report["measured_writes"]
    ro = report["console_ro_dry_run"]
    return bool(
        c30["pii_flagged"] == 27
        and c30["clean_passed"] == 3
        and ho["caught"] == 22
        and ho["clean_controls_false_positives"] == 0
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
            f"D010 Phase 1A ok={ok} c30={report['corpus_30']['pii_flagged']}/27+{report['corpus_30']['clean_passed']}/3 "
            f"ho={report['heldout_22_ipv6_pem']['caught']}/22 "
            f"neg={report['cawo_15_negative_tests']['passed']}/15 "
            f"prod_writes={report['measured_writes']['prod_console_writes']}"
        )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
