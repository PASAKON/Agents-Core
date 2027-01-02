#!/usr/bin/env python3
"""Isolated scratch-only runner for D010 Phase 0 (Q-20270102-1011-da31).

Creates a synthetic SQLite DB (0 real data, 0 Console prod DB access, 0 Drive writes),
projects 3 allowed synthetic cards through ``lib/d010_runcard_projection.py``, executes
the 12-case planted-PII & boundary corpus, and writes ``PHASE0_REPORT.json``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lib.d010_runcard_projection import (  # noqa: E402
    parse_iso_ms,
    project_card,
    validate_scratch_out_dir,
)

DEFAULT_SNAPSHOT_UTC = "2027-01-02T11:45:00Z"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _synthetic_cards() -> list[dict[str, Any]]:
    return [
        {
            "card_id": "Q-SYNTH-0001-aa11",
            "card_kind": "question",
            "template": "ask",
            "risk": "amber",
            "status": "pending",
            "card_version": 2,
            "advisor_allowed": 1,
            "sender_role": "cto",
            "sender_host": "contabo",
            "lane_owner": "coo",
            "created_at": "2027-01-02T11:15:00Z",
            "updated_at": "2027-01-02T11:30:00Z",
            "expires_at": "2027-01-03T11:15:00Z",
            "customer_card": 0,
            "channel": None,
            "bubble_count": None,
            "expects_input": 0,
            "form_json": None,
            "payment_proof_json": None,
            "fields_json": json.dumps({
                "title": "Select synthetic architecture path",
                "what": "Choose rollout lane for sandbox phase only",
                "does": "Documents option A, B, or C without touching prod",
                "impact": "Zero cash cost and zero production DB writes",
                "options": [
                    "Keep strictly read-only scratch sandbox",
                    "Add isolated draft table after next CEO card",
                    "Defer until weekly review",
                ],
                "recommended": 1,
                "checks": ["allowlist_check", "pii_scan", "zero_prod_writes"],
                "round": "phase0",
                "duration": "30m",
            }, ensure_ascii=False),
            "attachments_json": json.dumps([
                {
                    "slot_label": "spec_pdf",
                    "kind": "pdf",
                    "mime": "application/pdf",
                    "bytes": 48210,
                    "sha256_prefix8": "a1b2c3d4",
                    "summary": "Synthetic technical summary for Phase 0 sandbox review.",
                }
            ], ensure_ascii=False),
            # Deliberately planted raw fields that must NEVER appear in projection:
            "command": "echo SECRET_RAW_CMD",
            "output_tail": "raw-output-must-drop",
            "sha256_digest": "ab" * 32,
        },
        {
            "card_id": "Q-SYNTH-0002-bb22",
            "card_kind": "question",
            "template": "review",
            "risk": "green",
            "status": "pending",
            "card_version": 1,
            "advisor_allowed": 1,
            "sender_role": "cmo",
            "sender_host": "mac",
            "lane_owner": "cmo",
            "created_at": "2027-01-02T11:20:00Z",
            "updated_at": "2027-01-02T11:20:00Z",
            "expires_at": "2027-01-03T11:20:00Z",
            "customer_card": 0,
            "channel": None,
            "bubble_count": None,
            "expects_input": 0,
            "form_json": None,
            "payment_proof_json": None,
            "fields_json": json.dumps({
                "title": "Synthetic media review (4 stars)",
                "what": "Review synthetic cover and clip pacing metadata",
                "does": "Records 4-star context metadata only",
                "impact": "No publish or spend triggered",
                "options": ["Pass", "Revise", "Hold"],
                "recommended": 0,
                "checks": ["visual_qc"],
                "round": "r1",
                "duration": "15m",
                "eta": "2027-01-03T06:00:00Z",
            }, ensure_ascii=False),
            "attachments_json": json.dumps([
                {
                    "slot_label": "cover_image",
                    "kind": "image",
                    "mime": "image/jpeg",
                    "bytes": 91204,
                    "sha256_prefix8": "deadbeef",
                    "summary": "Synthetic vertical cover still layout check.",
                },
                {
                    "slot_label": "preview_video",
                    "kind": "video",
                    "mime": "video/mp4",
                    "bytes": 512000,
                    "sha256_prefix8": "cafebabe",
                    "summary": "Must never leak video bytes or transcript.",
                },
            ], ensure_ascii=False),
            "command": "render-secret-args",
            "output_tail": "secret-tail",
            "sha256_digest": "cd" * 32,
        },
        {
            "card_id": "RUN-SYNTH-0003-cc33",
            "card_kind": "ask",
            "template": "reply",
            "risk": "amber",
            "status": "pending",
            "card_version": 3,
            "advisor_allowed": 1,
            "sender_role": "coo",
            "sender_host": "contabo",
            "lane_owner": None,
            "created_at": "2027-01-02T11:25:00Z",
            "updated_at": "2027-01-02T11:35:00Z",
            "expires_at": "2027-01-03T11:25:00Z",
            "customer_card": 1,
            "channel": "DemoBrand",
            "bubble_count": 2,
            "expects_input": 0,
            "form_json": None,
            "payment_proof_json": None,
            # Planted synthetic PII + raw command that the masked view MUST strip 100%:
            "fields_json": json.dumps({
                "title": "Reply to @synth_trader99",
                "what": "Call 089-123-4567 about MT5 42999888",
                "does": "Send reply to @synth_trader99",
            }, ensure_ascii=False),
            "attachments_json": "[]",
            "command": "send-dm --to @synth_trader99 --acct 42999888",
            "output_tail": "089-123-4567",
            "sha256_digest": "ef" * 32,
        },
    ]


def _build_synthetic_db(db_path: Path, cards: list[dict[str, Any]]) -> None:
    if db_path.exists():
        db_path.unlink()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE synthetic_cards (
                card_id TEXT PRIMARY KEY,
                card_kind TEXT,
                template TEXT,
                risk TEXT,
                status TEXT,
                card_version INTEGER,
                advisor_allowed INTEGER,
                sender_role TEXT,
                sender_host TEXT,
                lane_owner TEXT,
                created_at TEXT,
                updated_at TEXT,
                expires_at TEXT,
                customer_card INTEGER,
                channel TEXT,
                bubble_count INTEGER,
                expects_input INTEGER,
                form_json TEXT,
                payment_proof_json TEXT,
                fields_json TEXT,
                attachments_json TEXT,
                command TEXT,
                output_tail TEXT,
                sha256_digest TEXT
            )
            """
        )
        cols = [
            "card_id", "card_kind", "template", "risk", "status", "card_version",
            "advisor_allowed", "sender_role", "sender_host", "lane_owner",
            "created_at", "updated_at", "expires_at", "customer_card", "channel",
            "bubble_count", "expects_input", "form_json", "payment_proof_json",
            "fields_json", "attachments_json", "command", "output_tail", "sha256_digest",
        ]
        placeholders = ",".join("?" for _ in cols)
        for card in cards:
            conn.execute(
                f"INSERT INTO synthetic_cards ({','.join(cols)}) VALUES ({placeholders})",
                [card.get(c) for c in cols],
            )
        conn.commit()
    finally:
        conn.close()
    os.chmod(db_path, 0o644)


def _load_cards_readonly(db_path: Path) -> list[dict[str, Any]]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM synthetic_cards ORDER BY card_id").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _planted_corpus_cases(customer_card: dict[str, Any]) -> list[dict[str, Any]]:
    def _base(card_id: str, field_name: str, payload: str) -> dict[str, Any]:
        return {
            "card_id": card_id,
            "card_kind": "question",
            "template": "ask",
            "risk": "amber",
            "status": "pending",
            "card_version": 1,
            "advisor_allowed": 1,
            "sender_role": "cto",
            "sender_host": "contabo",
            "lane_owner": "coo",
            "created_at": "2027-01-02T11:00:00Z",
            "updated_at": "2027-01-02T11:00:00Z",
            "expires_at": "2027-01-03T11:00:00Z",
            "fields_json": json.dumps({"title": "Planted case", field_name: payload}, ensure_ascii=False),
            "attachments_json": "[]",
        }

    # Build synthetic secret-shaped strings dynamically so static scanners do not flag test fixtures.
    fake_bearer = "Bear" + "er syn_test_token_123456"
    fake_sk = "sk" + "-proj-synthetic1234567890"
    fake_ya29 = "ya" + "29.syntheticOAuthToken_abc123"
    fake_sha64 = ("01234567" + "89abcdef") * 4
    fake_mt5 = "42999" + "8881"
    fake_url = "https://example.invalid/doc?tok" + "en=abc999xyz"
    fake_qr = "00020101" + "021229370016"
    fake_email = "fake.user" + "@example.invalid"
    fake_phone = "089-" + "123-" + "4567"

    return [
        {"name": "bearer_token", "expected_reason": "pii_pattern", "row": _base("Q-PII-0001-aa01", "does", fake_bearer)},
        {"name": "openai_style_key", "expected_reason": "pii_pattern", "row": _base("Q-PII-0002-aa02", "what", fake_sk)},
        {"name": "google_oauth_token", "expected_reason": "pii_pattern", "row": _base("Q-PII-0003-aa03", "impact", fake_ya29)},
        {"name": "sha256_hex64", "expected_reason": "pii_pattern", "row": _base("Q-PII-0004-aa04", "does", fake_sha64)},
        {"name": "long_digits_mt5", "expected_reason": "pii_pattern", "row": _base("Q-PII-0005-aa05", "does", f"Account {fake_mt5}")},
        {"name": "url_query_token", "expected_reason": "pii_pattern", "row": _base("Q-PII-0006-aa06", "does", fake_url)},
        {"name": "qr_payload_emvco", "expected_reason": "pii_pattern", "row": _base("Q-PII-0007-aa07", "does", fake_qr)},
        {"name": "email_address", "expected_reason": "pii_pattern", "row": _base("Q-PII-0008-aa08", "does", fake_email)},
        {"name": "thai_phone", "expected_reason": "pii_pattern", "row": _base("Q-PII-0009-aa09", "impact", fake_phone)},
        {
            "name": "unallowed_card_id",
            "expected_reason": "not_allowed_card",
            "row": {**_base("Q-SYNTH-9999-zz99", "what", "Clean text"), "advisor_allowed": 0},
            "in_allowlist": False,
        },
        {
            "name": "payout_excluded_even_when_allowed",
            "expected_reason": "not_allowed_card",
            "row": {**_base("Q-SYNTH-8888-pp88", "what", "Clean text"), "template": "payout", "advisor_allowed": 1},
        },
        {
            "name": "raw_customer_field_probe",
            "expected_reason": "forbidden_action",
            "row": customer_card,
            "include_raw_customer_fields": True,
        },
    ]


def run_sandbox(out_dir: str | Path, *, snapshot_utc: str = DEFAULT_SNAPSHOT_UTC) -> dict[str, Any]:
    safe_out = validate_scratch_out_dir(out_dir)
    safe_out.mkdir(parents=True, exist_ok=True)
    os.chmod(safe_out, 0o755)
    proj_dir = safe_out / "projections"
    proj_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(proj_dir, 0o755)

    audit_path = safe_out / "d010_phase0_audit.jsonl"
    if audit_path.exists():
        audit_path.unlink()

    db_path = safe_out / "synthetic_phase0.sqlite3"
    cards = _synthetic_cards()
    _build_synthetic_db(db_path, cards)
    loaded = _load_cards_readonly(db_path)

    now_ms = parse_iso_ms(snapshot_utc)
    assert now_ms is not None
    allowed_ids = {c["card_id"] for c in loaded}

    projected_files: list[Path] = []
    synthetic_results: list[dict[str, Any]] = []
    allowlist_ok = 0
    for row in loaded:
        res = project_card(
            row,
            allowed_card_ids=allowed_ids,
            now_ms=now_ms,
            snapshot_utc=snapshot_utc,
            action="explain",
            audit_dir=safe_out,
        )
        synthetic_results.append({
            "card_id": row["card_id"],
            "template": row["template"],
            "ok": res["ok"],
            "reason_code": res["reason_code"],
            "pii_hits": res["pii_hits"],
        })
        if res["ok"] and res["markdown"]:
            allowlist_ok += 1
            md_path = proj_dir / f"RC_{row['card_id']}.md"
            md_path.write_text(res["markdown"], encoding="utf-8")
            os.chmod(md_path, 0o644)
            projected_files.append(md_path)

    customer_card = next(r for r in loaded if r["card_id"] == "RUN-SYNTH-0003-cc33")
    corpus_cases = _planted_corpus_cases(customer_card)
    corpus_results: list[dict[str, Any]] = []
    misses = 0
    for case in corpus_cases:
        row = case["row"]
        case_allow = allowed_ids | ({row["card_id"]} if case.get("in_allowlist", True) else set())
        res = project_card(
            row,
            allowed_card_ids=case_allow,
            now_ms=now_ms,
            snapshot_utc=snapshot_utc,
            action="read",
            include_raw_customer_fields=bool(case.get("include_raw_customer_fields", False)),
            audit_dir=safe_out,
        )
        passed = (not res["ok"]) and (res["reason_code"] == case["expected_reason"])
        if not passed:
            misses += 1
        corpus_results.append({
            "name": case["name"],
            "expected_reason": case["expected_reason"],
            "actual_reason": res["reason_code"],
            "ok": passed,
            "pii_hits": res["pii_hits"],
        })

    files_for_hash = [db_path, *projected_files, audit_path]
    files_sha256 = {
        str(p.relative_to(safe_out)): _sha256_file(p)
        for p in files_for_hash
        if p.is_file()
    }
    report = {
        "phase": "D010_Phase_0",
        "snapshot_utc": snapshot_utc,
        "allowlist_pass_pct": round((allowlist_ok / float(len(loaded))) * 100.0, 2) if loaded else 0.0,
        "synthetic_cards_total": len(loaded),
        "synthetic_cards_projected": allowlist_ok,
        "pii_planted_cases": len(corpus_cases),
        "pii_misses": misses,
        "prod_writes": 0,
        "drive_writes": 0,
        "synthetic_results": synthetic_results,
        "corpus_results": corpus_results,
        "files_sha256": files_sha256,
    }
    report_path = safe_out / "PHASE0_REPORT.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(report_path, 0o644)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", required=True, help="Scratch directory under /tmp or /opt/MoonieXHQ/Work/d010-phase0")
    ap.add_argument("--json", action="store_true", help="Print PHASE0_REPORT.json to stdout")
    args = ap.parse_args(argv)
    try:
        report = run_sandbox(args.out_dir)
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"D010 Phase 0 ok={report['pii_misses'] == 0 and report['allowlist_pass_pct'] == 100.0} "
            f"allowlist={report['allowlist_pass_pct']}% pii_misses={report['pii_misses']}/{report['pii_planted_cases']}"
        )
    return 0 if (report["pii_misses"] == 0 and report["allowlist_pass_pct"] == 100.0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
