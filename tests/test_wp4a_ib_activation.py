"""Offline unit tests for Wave-1 WP-4A (`lib/ib_activation.py`, `ib_activation_funnel.py`, gateway, cgo_daily, care_runner)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import cgo_funnel_events as cfe  # noqa: E402
from lib import ib_activation as iba  # noqa: E402
from tools import care_runner, cgo_daily, ib_activation_funnel as ibf, lunar_gateway_api as lga  # noqa: E402

TEST_KEY = b"unit-test-hmac-key-0123456789abcdef"  # synthetic test-only key, never a real secret
NOW = datetime(2027, 1, 2, 17, 15, tzinfo=timezone.utc)


def test_classify_ib_activation_3_states_redaction_and_funnel_events(tmp_path: Path) -> None:
    sink = cfe.JsonlFunnelSink(tmp_path / "events.jsonl")
    env_ok = {cfe.HMAC_ENV_VAR: TEST_KEY.decode("utf-8")}

    # 1. unlinked
    v_unlinked = iba.classify_ib_activation(
        "xm", "12345678",
        lookup_fn=lambda _b, _a: {"broker": "xm", "accounts": [{"traderId": "99999999", "commission": 99.0}]},
        volume_fn=lambda *_a: (_ for _ in ()).throw(AssertionError("volume must not run when unlinked")),
        funnel_sink=sink, today_utc=NOW, env=env_ok,
    )
    assert v_unlinked["ok"] is True and v_unlinked["status"] == "unlinked" and v_unlinked["found"] is False
    assert "99999999" not in json.dumps(v_unlinked)
    assert "commission" not in json.dumps(v_unlinked)

    # 2. verified_0_lot (strips reward/commission/%/email/other clients)
    v_zero = iba.classify_ib_activation(
        "exness", "23456789",
        lookup_fn=lambda _b, _a: {
            "broker": "exness",
            "accounts": [
                {"client_account": "88888888", "reward_usd": 555.0},
                {"client_account": "23456789", "client_account_type": "Standard", "partner_code": "45775",
                 "email": "leak@example.com", "reward_usd": 12.34, "commission": 45.67, "split_pct": 30},
            ],
        },
        volume_fn=lambda _b, _a, _f, _t: {"broker": "exness", "lots": 0.0, "commission": 12.34},
        funnel_sink=sink, today_utc=NOW, env=env_ok,
    )
    assert v_zero["ok"] is True and v_zero["status"] == "verified_0_lot"
    assert v_zero["campaign_bucket"] == "exness_45775_mypasakon"
    assert v_zero["channel_id"] == "mypasakon"
    raw_zero = json.dumps(v_zero)
    for bad in ("88888888", "leak@example.com", "12.34", "45.67", "commission", "reward_usd", "split_pct"):
        assert bad not in raw_zero

    # 3. active_traded + idempotency + dormant flag check
    v_active = iba.classify_ib_activation(
        "xm", "34567890",
        lookup_fn=lambda _b, _a: {"found": True, "account_type": "UltraLow", "campaign": "Mooniex_BlackLiquidity_898DY"},
        volume_fn=lambda _b, _a, _f, _t: {"lots": 2.5, "commission": 100.0},
        funnel_sink=sink, days_since_bind=2, today_utc=NOW, env=env_ok,
    )
    assert v_active["ok"] is True and v_active["status"] == "active_traded"
    assert v_active["campaign_bucket"] == "xm_898DY_blackliquidity"
    assert v_active["lots_30d_bucket"] == "1.0-4.99"
    assert "commission" not in json.dumps(v_active)

    # Re-run active_traded -> idempotent, zero duplicate rows
    iba.classify_ib_activation(
        "xm", "34567890",
        lookup_fn=lambda _b, _a: {"found": True, "account_type": "UltraLow", "campaign": "898DY"},
        volume_fn=lambda _b, _a, _f, _t: {"lots": 2.5},
        funnel_sink=sink, today_utc=NOW, env=env_ok,
    )
    # Dormant 14d flag (read-only measurement, 0 sends)
    iba.classify_ib_activation(
        "xm", "45678901",
        lookup_fn=lambda _b, _a: {"found": True, "campaign": "QPHQ7"},
        volume_fn=lambda _b, _a, _f, _t: {"lots": 0.0},
        funnel_sink=sink, prior_first_lot=True, days_silent=14, today_utc=NOW, env=env_ok,
    )
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    types = [e["event_type"] for e in events]
    assert types.count("broker_verified_0_lot") == 2
    assert types.count("first_lot_traded") == 1
    assert types.count("active_30d_heartbeat") == 1
    assert types.count("dormant_14d_flagged") == 1
    # Missing HMAC key fails closed without breaking lookup verdict.
    v_nokey = iba.classify_ib_activation(
        "xm", "56789012",
        lookup_fn=lambda _b, _a: {"found": True, "campaign": "QPHQ7"},
        volume_fn=lambda _b, _a, _f, _t: {"lots": 0.0},
        funnel_sink=sink, today_utc=NOW, env={},
    )
    assert v_nokey["ok"] is True and v_nokey["status"] == "verified_0_lot"
    assert v_nokey["funnel_emitted"][0]["emitted"] is False


def test_48h_zero_lot_draft_queue_stays_draft_only() -> None:
    recs = [
        {"status": "verified_0_lot", "verified_at_utc": "2026-12-30T00:00:00Z"},
        {"status": "verified_0_lot", "verified_at_utc": "2027-01-02T10:00:00Z"},
        {"status": "active_traded", "verified_at_utc": "2026-12-30T00:00:00Z"},
    ]
    q = iba.build_zero_lot_48h_draft_queue(recs, now_utc=NOW, message_approved=False)
    assert q["mode"] == "draft_only" and q["send_allowed"] is False
    assert q["pilot_n_enrolled"] == 0 and q["due_48h_candidates"] == 1
    assert q["reason"] == "awaiting_ceo_runcard_message_approval"


def test_lunar_gateway_verify_activation_endpoint_and_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    api_key = "test-gateway-key-0123456789abcdef"
    svc = lga.LunarGatewayService(
        api_key=api_key,
        proposals_db=tmp_path / "props.sqlite3",
        activation_fn=lambda b, a: {"ok": True, "broker": b, "found": True, "status": "verified_0_lot", "lots_30d": 0.0},
    )
    # Unauthorized rejected
    code_unauth, _ = svc.dispatch("GET", "/internal/lunar/verify-activation?broker=xm&account=12345678", {})
    assert code_unauth == 401
    # Invalid broker / account rejected
    hdr = {"X-Lunar-Gateway-Key": api_key}
    assert svc.dispatch("GET", "/internal/lunar/verify-activation?broker=foo&account=12345678", hdr)[0] == 422
    assert svc.dispatch("POST", "/internal/lunar/verify-activation", hdr, {"broker": "xm", "account_id": "abc"})[0] == 422
    # GET and POST succeed
    c_get, r_get = svc.dispatch("GET", "/internal/lunar/verify-activation?broker=xm&account=12345678", hdr)
    c_post, r_post = svc.dispatch("POST", "/internal/lunar/verify-activation", hdr, {"broker": "exness", "account_id": "23456789"})
    assert c_get == 200 and r_get["status"] == "verified_0_lot"
    assert c_post == 200 and r_post["broker"] == "exness"

    monkeypatch.setattr(iba, "classify_ib_activation", lambda b, a: {"ok": True, "broker": b, "status": "active_traded"})
    rc = lga.main(["--verify-activation", "xm", "12345678"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["status"] == "active_traded"


def test_ib_activation_funnel_null_not_0_and_zero_pii_and_cgo_daily_embed(tmp_path: Path) -> None:
    events = [
        {"event_type": "broker_verified_0_lot", "occurred_at_utc": "2027-01-01T10:00:00Z", "trader_hash": "th_" + "a" * 24, "broker": "xm", "campaign_code": "QPHQ7"},
        {"event_type": "active_30d_heartbeat", "occurred_at_utc": "2027-01-02T10:00:00Z", "trader_hash": "th_" + "b" * 24, "broker": "xm", "campaign_code": "898DY"},
        {"event_type": "first_lot_traded", "occurred_at_utc": "2027-01-02T12:00:00Z", "trader_hash": "th_" + "b" * 24, "broker": "xm", "campaign_code": "898DY"},
        {"event_type": "chat_unfollowed", "occurred_at_utc": "2027-01-01T15:00:00Z", "lead_hash": "lh_" + "c" * 24},
    ]
    payload, out_path = ibf.export_ib_activation_funnel(
        date_str="2027-01-03",
        out_path=tmp_path / "state" / "cgo" / "daily" / "2027-01-03" / "ib_activation_funnel.json",
        events=events,
        partner_exness_status="ok",
        partner_xm_status="ok",
        now_utc=NOW,
    )
    assert out_path.is_file()
    assert payload["schema_version"] == "ib-activation-funnel.v1"
    assert payload["pii_scrubbed"] is True
    assert payload["totals"]["verified_0_lot_pool"] == 1
    assert payload["totals"]["active_traded_30d"] == 1
    assert payload["totals"]["line_chat_unfollowed_7d"] == 1
    assert payload["by_campaign"]["xm_QPHQ7_mypasakon"]["verified_0_lot"] == 1
    assert payload["by_campaign"]["xm_898DY_blackliquidity"]["active_traded_30d"] == 1
    assert payload["wave1_pilots"]["K-20261230-001"]["d7_activation_pct"] is None
    assert payload["wave1_pilots"]["K-20261230-002"]["d30_survival_pct"] is None
    assert payload["wave1_pilots"]["K-20261230-003"]["line_claim_to_verified_ib_pct"] is None

    # Rejects 0.0 when pilot_n_enrolled == 0 (Null-Not-0 invariant)
    bad_zero = json.loads(json.dumps(payload))
    bad_zero["wave1_pilots"]["K-20261230-001"]["d7_activation_pct"] = 0.0
    with pytest.raises(ibf.FunnelArtifactError):
        ibf.validate_funnel_artifact(bad_zero)

    # Rejects leaked hashes / raw IDs / dollar keys
    bad_pii = json.loads(json.dumps(payload))
    bad_pii["wave1_pilots"]["K-20261230-001"]["reason"] = "lh_" + "a" * 24
    with pytest.raises(ibf.FunnelArtifactError):
        ibf.validate_funnel_artifact(bad_pii)

    # cgo_daily digest embeds cleanly when present and degrades gracefully when absent
    cfg = cgo_daily.load_config(ROOT / "config" / "cgo-daily.yaml")
    d_with = cgo_daily.build_daily_digest(date_str="2027-01-03", cfg=cfg, root=tmp_path)
    assert d_with["ib_activation_funnel"]["available"] is True
    assert d_with["ib_activation_funnel"]["totals"]["verified_0_lot_pool"] == 1
    d_without = cgo_daily.build_daily_digest(date_str="2027-01-04", cfg=cfg, root=tmp_path)
    assert d_without["ib_activation_funnel"]["available"] is False
    assert "missing" in d_without["ib_activation_funnel"]["reason"]


def test_care_runner_mypasakoncta_default_off_and_3_state_flow(tmp_path: Path) -> None:
    line_uid = "U" + "f0e1d2c3" * 4
    sink = cfe.JsonlFunnelSink(tmp_path / "mpk_events.jsonl")

    # Default OFF: MPK_WAVE1_CTA_LIVE unset must NOT trigger starter template (falls through to LLM check).
    with pytest.raises(RuntimeError, match="care_llm_missing_credentials"):
        care_runner.invoke_care_llm_turn(
            customer_id=line_uid,
            display_name="Trader",
            history_data={"untrusted_inbound": [], "outbound_timed": []},
            events_data=[{"type": "text", "text": "mypasakoncta"}],
            media_dir=tmp_path,
            media_files=[],
            account_slug="mooniex",
            env={"LUNAR_AGNO_URL": ""},
        )

    env_on = {care_runner.MPK_WAVE1_CTA_ENV: "1", "LUNAR_AGNO_URL": "", cfe.HMAC_ENV_VAR: TEST_KEY.decode("utf-8")}
    d1 = care_runner.invoke_care_llm_turn(
        customer_id=line_uid,
        display_name="Trader",
        history_data={"untrusted_inbound": [], "outbound_timed": []},
        events_data=[{"type": "text", "text": "mypasakoncta"}],
        media_dir=tmp_path,
        media_files=[],
        account_slug="mooniex",
        env=env_on,
    )
    assert d1["reason"] == "mpk_wave1_cta_starter_delivered"
    assert "QPHQ7" in "\n".join(d1["bubbles"]) and "45775" in "\n".join(d1["bubbles"])

    hist = {
        "untrusted_inbound": [["mypasakoncta", "[]", "2027-01-01T01:00:00Z"], ["ใช้ XM", "[]", "2027-01-01T01:01:00Z"]],
        "outbound_timed": [
            [json.dumps([{"type": "text", "text": d1["bubbles"][1]}], ensure_ascii=False), "sent", "2027-01-01T01:00:05Z"],
            [json.dumps([{"type": "text", "text": "ส่งเลข MT5 ID มาได้เลยครับ"}], ensure_ascii=False), "sent", "2027-01-01T01:01:05Z"],
        ],
    }
    for state, expected_reason in (
        ("unlinked", "mpk_wave1_account_unlinked"),
        ("verified_0_lot", "mpk_wave1_verified_0_lot"),
        ("active_traded", "mpk_wave1_active_traded"),
    ):
        dec = care_runner.invoke_care_llm_turn(
            customer_id=line_uid,
            display_name="Trader",
            history_data=hist,
            events_data=[{"type": "text", "text": "66778899"}],
            media_dir=tmp_path,
            media_files=[],
            account_slug="mooniex",
            env=env_on,
            funnel_sink=sink,
            activation_fn=lambda _b, _a, s=state: {"ok": True, "status": s},
        )
        assert dec["reason"] == expected_reason

    rows = [json.loads(line) for line in (tmp_path / "mpk_events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1 and rows[0]["event_type"] == "account_number_submitted" and rows[0]["channel_id"] == "mypasakon"
    assert "66778899" not in json.dumps(rows)
