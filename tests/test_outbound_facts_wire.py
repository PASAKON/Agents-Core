"""Tests for wiring lib/care/outbound_facts across all 4 LuNar/Care outbound paths."""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

from lib.care import outbound_facts as obf
from lib.care.outbox import Outbox
from tools.bl_dm import lunar as bl_lunar
from tools.bl_line_oa import engine as bl_line_engine
from tools.lunar_gateway_api import LunarGatewayService


def _make_outbox(tmp_path: Path) -> Outbox:
    conn = sqlite3.connect(str(tmp_path / "care.db"))
    ob = Outbox(conn)
    ob.init_schema()
    return ob


def _make_gateway(tmp_path: Path) -> tuple[LunarGatewayService, list[str]]:
    alerts: list[str] = []
    svc = LunarGatewayService(
        api_key="k" * 32,
        proposals_db=tmp_path / "proposals.sqlite3",
        care_db_dir=tmp_path / "care",
        notify_coo_fn=lambda body: alerts.append(body) or True,
        drain_fn=lambda **kw: {"ok": True},
    )
    return svc, alerts


def _no_pii_in_logs(caplog: pytest.LogCaptureFixture, *forbidden: str) -> None:
    joined = "\n".join(rec.getMessage() for rec in caplog.records)
    for bad in forbidden:
        assert bad not in joined, f"PII leaked into logs: {bad!r}"


def test_default_config_mode_is_log_only_and_warns_on_bad_or_unreadable(tmp_path: Path, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING, logger="lib.care.outbound_facts")
    assert obf.outbound_facts_mode() == "log_only"

    bad_cfg = tmp_path / "bad.yaml"
    bad_cfg.write_text("outbound_facts_gate:\n  mode: typo_mode\n", encoding="utf-8")
    assert obf.outbound_facts_mode(bad_cfg) == "log_only"
    assert "typo_mode" in caplog.text

    caplog.clear()
    missing_cfg = tmp_path / "does-not-exist.yaml"
    assert obf.outbound_facts_mode(missing_cfg) == "log_only"
    assert "FileNotFoundError" in caplog.text


def test_outbox_enqueue_and_claim_sending_all_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING, logger="lib.care.outbound_facts")
    ob = _make_outbox(tmp_path)
    secret_name = "CUST_DISPLAY_SECRET_XYZ"
    bad_url = "https://evil-unverified.example/SECRET_PATH_TOKEN"

    # Allowed case (official BL XM code)
    rid_ok, created = ob.enqueue(
        idempotency_key="k-ok",
        recipient_id="U1",
        recipient_display_name=secret_name,
        message_kind="care_reply",
        payload=[{"type": "text", "text": "898DY"}],
        channel_basic_id="@484hmkqs",
        facts_mode="enforce",
    )
    assert created is True
    assert ob.claim_sending(rid_ok, "oa_browser", facts_mode="enforce") is True

    # Log-only default allows unverified URL while logging sanitized reason only (no PII / no full URL)
    rid_log, _ = ob.enqueue(
        idempotency_key="k-log",
        recipient_id="U2",
        recipient_display_name=secret_name,
        message_kind="care_reply",
        payload=[{"type": "text", "text": f"ลองดูที่ {bad_url}"}],
        channel_basic_id="@484hmkqs",
        facts_mode="log_only",
    )
    assert ob.get(rid_log)["state"] == "queued"
    assert ob.claim_sending(rid_log, "oa_browser", facts_mode="log_only") is True
    assert "unverified_url" in caplog.text
    _no_pii_in_logs(caplog, secret_name, "SECRET_PATH_TOKEN", bad_url)

    # Blocked at enqueue in enforce mode
    with pytest.raises(obf.OutboundFactsBlockedError) as exc_info:
        ob.enqueue(
            idempotency_key="k-block-enq",
            recipient_id="U3",
            recipient_display_name=secret_name,
            message_kind="care_reply",
            payload=[{"type": "text", "text": f"ลิงก์ {bad_url}"}],
            channel_basic_id="@484hmkqs",
            facts_mode="enforce",
        )
    assert "unverified_url" in exc_info.value.reasons

    # Blocked at claim_sending in enforce mode (row enqueued under log_only, then flipped to enforce)
    # Also notifies COS ONCE per row (channel, row_id, sanitized reason only; zero customer text).
    cos_alerts: list[str] = []
    rid_block_claim, _ = ob.enqueue(
        idempotency_key="k-block-claim",
        recipient_id="U4",
        recipient_display_name=secret_name,
        message_kind="care_reply",
        payload=[{"type": "text", "text": f"ลิงก์ {bad_url}"}],
        channel_basic_id="@484hmkqs",
        facts_mode="log_only",
    )
    assert ob.claim_sending(rid_block_claim, "oa_browser", facts_mode="enforce", notify_fn=cos_alerts.append) is False
    row = ob.get(rid_block_claim)
    assert row["state"] == "failed"
    assert str(row["last_error"]).startswith("outbound_facts_blocked:unverified_url")
    assert len(cos_alerts) == 1
    assert f"row_id={rid_block_claim}" in cos_alerts[0]
    assert "unverified_url" in cos_alerts[0]
    assert secret_name not in cos_alerts[0]
    assert bad_url not in cos_alerts[0]
    # Repeated claim_sending must NOT send a duplicate COS alert for the same row.
    ob._notify_outbound_facts_blocked(rid_block_claim, "black_liquidity", ["unverified_url"])
    assert len(cos_alerts) == 1

    # Human reply (CEO/COS) is NEVER blocked even in enforce mode (enqueue + claim_sending)
    rid_human, _ = ob.enqueue(
        idempotency_key="k-human",
        recipient_id="U5",
        recipient_display_name=secret_name,
        message_kind="care_reply",
        payload=[{"type": "text", "text": f"ลิงก์ {bad_url}"}],
        channel_basic_id="@484hmkqs",
        author="cos",
        facts_mode="enforce",
    )
    assert ob.claim_sending(rid_human, "oa_browser", facts_mode="enforce") is True

    # Unknown channel ALWAYS blocked even in log_only
    with pytest.raises(obf.OutboundFactsBlockedError) as exc_ch:
        ob.enqueue(
            idempotency_key="k-bad-ch",
            recipient_id="U6",
            recipient_display_name=secret_name,
            message_kind="care_reply",
            payload=[{"type": "text", "text": "สวัสดีครับ"}],
            channel_basic_id="@unknown_chan",
            facts_mode="log_only",
        )
    assert "unknown_channel" in exc_ch.value.reasons

    # Gate exception ALWAYS blocked even in log_only (both enqueue and claim_sending)
    rid_exc, _ = ob.enqueue(
        idempotency_key="k-exc-claim",
        recipient_id="U7",
        recipient_display_name=secret_name,
        message_kind="care_reply",
        payload=[{"type": "text", "text": "สวัสดีครับ"}],
        channel_basic_id="@484hmkqs",
        facts_mode="log_only",
    )

    def boom(*a, **kw):
        raise RuntimeError(f"boom with {secret_name}")

    monkeypatch.setattr(obf, "check_outbound_facts", boom)
    with pytest.raises(obf.OutboundFactsBlockedError) as exc_enq:
        ob.enqueue(
            idempotency_key="k-exc-enq",
            recipient_id="U8",
            recipient_display_name=secret_name,
            message_kind="care_reply",
            payload=[{"type": "text", "text": "สวัสดีครับ"}],
            channel_basic_id="@484hmkqs",
            facts_mode="log_only",
        )
    assert "gate_error:RuntimeError" in exc_enq.value.reasons
    exc_alerts: list[str] = []
    assert ob.claim_sending(rid_exc, "oa_browser", facts_mode="log_only", notify_fn=exc_alerts.append) is False
    assert ob.get(rid_exc)["last_error"] == "outbound_facts_blocked:gate_error:RuntimeError"
    assert len(exc_alerts) == 1
    assert f"row_id={rid_exc}" in exc_alerts[0]
    _no_pii_in_logs(caplog, secret_name, "SECRET_PATH_TOKEN", bad_url)


def test_lunar_gateway_chat_action_all_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING, logger="lib.care.outbound_facts")
    svc, alerts = _make_gateway(tmp_path)
    hdrs = {"X-Lunar-Gateway-Key": "k" * 32}
    bad_code = "FAKECODE999"
    secret_name = "GW_CUSTOMER_SECRET_NAME"

    # Enforce mode comes ONLY from config (outbound_facts_mode), never from request payload.
    monkeypatch.setattr(obf, "outbound_facts_mode", lambda _p=None: "enforce")

    # Allowed
    code, body = svc.dispatch("POST", "/internal/lunar/winbox/chat-action", hdrs, {
        "channel": "black_liquidity",
        "customer_id": "U100",
        "display_name": secret_name,
        "bubbles": ["898DY"],
    })
    assert code == 200 and body["ok"] is True

    # Blocked in enforce mode -> 422, escalated to COS, NOT queued
    code, body = svc.dispatch("POST", "/internal/lunar/winbox/chat-action", hdrs, {
        "channel": "black_liquidity",
        "customer_id": "U101",
        "display_name": secret_name,
        "bubbles": [f"รหัสพาร์ทเนอร์ {bad_code}"],
    })
    assert code == 422 and body["code"] == "outbound_facts_blocked"
    assert len(alerts) == 1
    assert "unverified_code" in alerts[0]
    assert secret_name not in alerts[0]

    # Bypass attempts via payload author=ceo|cos|human and facts_mode=log_only MUST still be blocked!
    for spoof_author in ("ceo", "cos", "human"):
        code, body = svc.dispatch("POST", "/internal/lunar/winbox/chat-action", hdrs, {
            "channel": "black_liquidity",
            "customer_id": f"U102-{spoof_author}",
            "display_name": secret_name,
            "bubbles": [f"รหัสพาร์ทเนอร์ {bad_code}"],
            "author": spoof_author,
            "facts_mode": "log_only",
        })
        assert code == 422 and body["code"] == "outbound_facts_blocked", f"bypass succeeded for author={spoof_author}"

    # Unknown channel -> 422
    code, body = svc.dispatch("POST", "/internal/lunar/winbox/chat-action", hdrs, {
        "channel": "unknown_brand",
        "customer_id": "U103",
        "display_name": secret_name,
        "bubbles": ["สวัสดีครับ"],
    })
    assert code == 422

    # Gate exception -> ALWAYS blocked even in log_only config mode
    monkeypatch.setattr(obf, "outbound_facts_mode", lambda _p=None: "log_only")
    monkeypatch.setattr(obf, "check_outbound_facts", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    code, body = svc.dispatch("POST", "/internal/lunar/winbox/chat-action", hdrs, {
        "channel": "black_liquidity",
        "customer_id": "U104",
        "display_name": secret_name,
        "bubbles": ["สวัสดีครับ"],
    })
    assert code == 422 and body["code"] == "outbound_facts_blocked"
    assert "gate_error:RuntimeError" in body["reasons"]
    _no_pii_in_logs(caplog, secret_name, bad_code)


def test_bl_dm_lunar_all_rules(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING, logger="lib.care.outbound_facts")
    msgs = [{"direction": "in", "text": "สนใจรีเบตครับ"}]

    # Allowed
    ok_dec = bl_lunar.plan_lunar_turn(msgs, facts_mode="enforce")
    assert ok_dec.action == "reply"

    # Blocked (unverified code returned by Agno) in enforce mode
    bad_agno = lambda _u, _p: {
        "ok": True,
        "action": "reply",
        "bubbles": ["รหัสพาร์ทเนอร์ FAKE777 ครับ"],
    }
    blk = bl_lunar.plan_lunar_turn_or_agno(msgs, customer_id="CUST_ID_SHOULD_NOT_LOG", agno_transport=bad_agno, facts_mode="enforce")
    assert blk.action == "needs_human"
    assert blk.bubbles == ()
    assert blk.reason.startswith("outbound_facts_blocked:unverified_code")
    _no_pii_in_logs(caplog, "CUST_ID_SHOULD_NOT_LOG")

    # Human author allowed even in enforce mode
    hum = bl_lunar.plan_lunar_turn_or_agno(msgs, customer_id="C1", agno_transport=bad_agno, author="cos", facts_mode="enforce")
    assert hum.action == "reply"

    # Unknown channel ALWAYS blocked even in log_only
    unk = bl_lunar.plan_lunar_turn(msgs, channel_slug="unknown_ch", facts_mode="log_only")
    assert unk.action == "needs_human"
    assert "unknown_channel" in unk.reason

    # Gate exception ALWAYS blocked even in log_only
    monkeypatch.setattr(obf, "check_outbound_facts", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    err = bl_lunar.plan_lunar_turn(msgs, facts_mode="log_only")
    assert err.action == "needs_human"
    assert "gate_error:RuntimeError" in err.reason
    _no_pii_in_logs(caplog, "FAKE777", "สนใจรีเบตครับ")


def test_bl_line_oa_engine_all_rules(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    caplog.set_level(logging.WARNING, logger="lib.care.outbound_facts")
    msgs = [{"direction": "in", "text": "สนใจรีเบตครับ"}]

    # Allowed
    ok_dec = bl_line_engine.plan_bl_line_oa_turn(msgs, facts_mode="enforce")
    assert ok_dec.action == "reply"

    # Blocked (unverified link injected via private_vars) in enforce mode
    blk = bl_line_engine.plan_bl_line_oa_turn(
        [{"direction": "in", "text": "ขอลิงก์ Exness ครับ"}],
        private_vars={"exness_link": "https://evil-unverified.example/signup"},
        facts_mode="enforce",
    )
    assert blk.action == "needs_human"
    assert blk.bubbles == ()
    assert blk.reason.startswith("outbound_facts_blocked:unverified_url")

    # Human author allowed even in enforce mode
    hum = bl_line_engine.plan_bl_line_oa_turn(
        [{"direction": "in", "text": "ขอลิงก์ Exness ครับ"}],
        private_vars={"exness_link": "https://evil-unverified.example/signup"},
        author="ceo",
        facts_mode="enforce",
    )
    assert hum.action == "reply"

    # Unknown channel ALWAYS blocked even in log_only
    unk = bl_line_engine.plan_bl_line_oa_turn(msgs, channel_slug="unknown_ch", facts_mode="log_only")
    assert unk.action == "needs_human"
    assert "unknown_channel" in unk.reason

    # Gate exception ALWAYS blocked even in log_only
    monkeypatch.setattr(obf, "check_outbound_facts", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    err = bl_line_engine.plan_bl_line_oa_turn(msgs, facts_mode="log_only")
    assert err.action == "needs_human"
    assert "gate_error:RuntimeError" in err.reason
    _no_pii_in_logs(caplog, "evil-unverified.example", "สนใจรีเบตครับ")
