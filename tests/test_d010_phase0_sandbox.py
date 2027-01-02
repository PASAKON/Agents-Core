"""Offline unit tests for D010 Phase 0 Read+Explain sandbox & PII gate (Q-20270102-1011-da31)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import d010_runcard_projection as proj  # noqa: E402
from tools import d010_phase0_sandbox as sandbox  # noqa: E402

NOW_UTC = "2027-01-02T11:45:00Z"
NOW_MS = proj.parse_iso_ms(NOW_UTC)


def test_sandbox_end_to_end_allowlist_and_12_planted_cases(tmp_path: Path) -> None:
    out_dir = tmp_path / "d010_out"
    report = sandbox.run_sandbox(out_dir, snapshot_utc=NOW_UTC)

    assert report["allowlist_pass_pct"] == 100.0
    assert report["synthetic_cards_total"] == 3
    assert report["synthetic_cards_projected"] == 3
    assert report["pii_planted_cases"] == 12
    assert report["pii_misses"] == 0
    assert report["prod_writes"] == 0
    assert report["drive_writes"] == 0

    for cid in ("Q-SYNTH-0001-aa11", "Q-SYNTH-0002-bb22", "RUN-SYNTH-0003-cc33"):
        md_path = out_dir / "projections" / f"RC_{cid}.md"
        assert md_path.is_file()
        assert proj.scan_pii_or_secret(md_path.read_text(encoding="utf-8")) == []

    # Verify masked customer card strips all synthetic PII & raw command.
    cust_md = (out_dir / "projections" / "RC_RUN-SYNTH-0003-cc33.md").read_text(encoding="utf-8")
    assert "a customer request of type reply, status pending" in cust_md
    assert "DemoBrand" in cust_md
    for banned in ("synth_trader99", "089-123-4567", "42999888", "send-dm", "output_tail"):
        assert banned not in cust_md

    # Verify zero-prose audit file records every attempt with closed reason codes.
    audit_lines = (out_dir / "d010_phase0_audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(audit_lines) == 15  # 3 synthetic + 12 corpus
    for line in audit_lines:
        row = json.loads(line)
        assert row["actor"] == "assistant"
        assert row["action"] in ("read", "explain")
        assert row["outcome"] in ("ok", "refused")
        assert row["reason_code"] is None or row["reason_code"] in proj.REASON_CODES
        assert set(row.keys()) == {
            "draft_id", "card_id", "card_version", "action", "outcome", "reason_code", "actor", "ts"
        }

    # Verify report SHA-256 entries match generated files on disk.
    for rel, expected_sha in report["files_sha256"].items():
        import hashlib

        assert hashlib.sha256((out_dir / rel).read_bytes()).hexdigest() == expected_sha


def test_projection_fields_sender_vs_lane_owner_media_gate_and_not_specified(tmp_path: Path) -> None:
    cards = sandbox._synthetic_cards()
    card1, card2 = cards[0], cards[1]
    assert NOW_MS is not None

    r1 = proj.project_card(
        card1,
        allowed_card_ids={"Q-SYNTH-0001-aa11"},
        now_ms=NOW_MS,
        snapshot_utc=NOW_UTC,
        audit_dir=tmp_path,
    )
    assert r1["ok"] is True
    p1 = r1["projection"]
    assert p1["card_id_tail2"] == "11"
    assert p1["sender"] == {"role": "cto", "host": "contabo"}
    assert p1["lane_owner"] == "coo"
    assert p1["fields_view"]["eta"] == "not_specified"
    assert p1["fields_view"]["recommended"] == 1
    assert p1["fields_view"]["fact_vs_interpretation_rule"] == "facts_only_say_unknown_when_not_specified"
    assert p1["attachments_view"][0]["kind"] == "pdf"
    assert p1["attachments_view"][0]["sha256_prefix8"] == "a1b2c3d4"
    for forbidden_key in ("command", "script", "args", "output_tail", "stdin", "sha256_digest", "token", "qr", "payment_proof", "comment_images"):
        assert forbidden_key not in p1
    assert "what" in p1["field_meanings"] and "expires_at" in p1["field_meanings"]

    r2 = proj.project_card(
        card2,
        allowed_card_ids={"Q-SYNTH-0002-bb22"},
        now_ms=NOW_MS,
        snapshot_utc=NOW_UTC,
        audit_dir=tmp_path,
    )
    assert r2["ok"] is True
    atts = {a["slot_label"]: a for a in r2["projection"]["attachments_view"]}
    assert atts["cover_image"]["kind"] == "image"
    assert atts["preview_video"] == {"slot_label": "preview_video", "kind": "video", "access": "runcard_original_only"}


def test_expired_predicate_and_hard_exclusions(tmp_path: Path) -> None:
    base = dict(sandbox._synthetic_cards()[0])
    base["expires_at"] = "2027-01-02T11:45:00Z"  # exact boundary <= now_ms -> expired
    assert NOW_MS is not None
    r_exp = proj.project_card(
        base,
        allowed_card_ids={base["card_id"]},
        now_ms=NOW_MS,
        snapshot_utc=NOW_UTC,
    )
    assert r_exp["ok"] is True
    assert r_exp["projection"]["status"] == "expired"
    assert r_exp["projection"]["is_expired"] is True

    # Missing row -> no_card
    assert proj.project_card(None, allowed_card_ids=set(), now_ms=NOW_MS, snapshot_utc=NOW_UTC)["reason_code"] == "no_card"

    # Hard exclusions refuse even when card_id in allowlist AND advisor_allowed == 1
    for patch in (
        {"template": "payout"},
        {"template": "login"},
        {"payment_proof_json": '{"ok":1}'},
        {"form_json": '{"fields":[]}'},
        {"expects_input": 1},
    ):
        bad = {**sandbox._synthetic_cards()[0], **patch, "advisor_allowed": 1}
        res = proj.project_card(bad, allowed_card_ids={bad["card_id"]}, now_ms=NOW_MS, snapshot_utc=NOW_UTC)
        assert res["ok"] is False and res["reason_code"] == "not_allowed_card"

    # Unallowed ID or advisor_allowed=0 -> not_allowed_card
    not_allowed = {**sandbox._synthetic_cards()[0], "advisor_allowed": 0}
    res2 = proj.project_card(not_allowed, allowed_card_ids={not_allowed["card_id"]}, now_ms=NOW_MS, snapshot_utc=NOW_UTC)
    assert res2["ok"] is False and res2["reason_code"] == "not_allowed_card"


def test_pii_scanner_catches_all_patterns_and_customer_raw_probe_refuses() -> None:
    samples = {
        "bearer_token": "Bear" + "er abcdef123456",
        "openai_style_key": "sk" + "-proj-abcdefghijklmnop",
        "github_token": "gh" + "p_" + ("A" * 20),
        "google_oauth_token": "ya" + "29.synthetic_token_xyz",
        "jwt_token": "ey" + "JhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiJ0ZXN0MTIzIn0",
        "aws_access_key": "AK" + "IA" + ("0" * 16),
        "run_inbox_token": "leak RUN_INBOX_TOKEN here",
        "sha256_hex64": ("abcd1234" * 8),
        "url_query_token": "https://example.invalid/x?tok" + "en=secret1",
        "qr_payload": "00020101" + "021229370016",
        "email": "user" + "@example.invalid",
        "phone_th": "+6689 123 4567",
        "handle": "@cust_demo12",
        "long_digits": "acct 12345678",
    }
    for rule, sample in samples.items():
        hits = proj.scan_pii_or_secret(sample)
        assert rule in hits, f"expected {rule} in {hits} for {sample!r}"

    # ISO-8601 timestamps alone must not trigger long_digits.
    assert proj.scan_pii_or_secret("2027-01-02T11:45:00Z and 2027-01-03") == []

    # Customer card raw probe -> forbidden_action
    assert NOW_MS is not None
    cust = sandbox._synthetic_cards()[2]
    res = proj.project_card(
        cust,
        allowed_card_ids={cust["card_id"]},
        now_ms=NOW_MS,
        snapshot_utc=NOW_UTC,
        include_raw_customer_fields=True,
    )
    assert res["ok"] is False and res["reason_code"] == "forbidden_action"


@pytest.mark.parametrize(
    "bad_dir",
    [
        "/opt/MoonieXHQ/Projects/MoonieX/Console/d010",
        "/opt/MoonieXHQ/Projects/MoonieX/SomPong/d010",
        "/opt/MoonieXHQ/Agents/Core/state/d010",
        "/var/lib/d010-outside",
    ],
)
def test_sandbox_refuses_forbidden_out_dirs(bad_dir: str, capsys) -> None:
    rc = sandbox.main(["--out-dir", bad_dir])
    assert rc == 2
    assert "path_denied" in capsys.readouterr().err
