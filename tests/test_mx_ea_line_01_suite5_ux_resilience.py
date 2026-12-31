"""MX-EA-LINE-01 Mandatory Suite 5: Rich Menu, Flex UX, Long Thai, Empty Data & 429/5xx Fallback."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROTO_ROOT = Path(__file__).resolve().parent.parent / "prototypes" / "mx-ea-line-01"
if str(PROTO_ROOT) not in sys.path:
    sys.path.insert(0, str(PROTO_ROOT))

from mx_ea_line import (  # noqa: E402
    AccountEnv,
    AccountKey,
    AccountRecord,
    AccountSnapshot,
    CommandRecord,
    CommandState,
    CommandType,
    EMPTY_DATA_TEXT,
    IBStatus,
    LineSendError,
    PerUserRichMenuManager,
    RetryableLineClient,
    build_action_confirmation_flex,
    build_ea_status_flex,
    build_execution_result_flex,
    build_offline_stale_flex,
    build_pending_verification_flex,
    build_rich_menu_specs,
    build_start_pairing_flex,
)
from mx_ea_line.flex_messages import MAX_ALT_TEXT, safe_thai_text  # noqa: E402
from mx_ea_line.rich_menu import EA_TAB_BUTTONS  # noqa: E402


def test_rich_menu_specs_tab_switch_and_per_user_restore():
    specs = build_rich_menu_specs()
    assert specs["tab1_services"]["overridesChannelDefault"] is False
    assert specs["tab2_ea"]["overridesChannelDefault"] is False
    ea_labels = [a["action"]["label"] for a in specs["tab2_ea"]["areas"][2:]]
    assert tuple(ea_labels) == EA_TAB_BUTTONS

    mgr = PerUserRichMenuManager(channel_default_menu_id="richmenu-channel-default")
    mgr.set_existing_user_menu("U_VIP", "richmenu-vip-old")
    mgr.set_existing_user_menu("U_CARE", "richmenu-care-only")

    mgr.link_ea_user("U_VIP", initial_tab="ea")
    mgr.link_ea_user("U_DEFAULT_USER", initial_tab="services")
    assert mgr.get_active_tab("U_VIP") == "ea"
    assert mgr.get_active_tab("U_DEFAULT_USER") == "services"
    assert mgr.channel_default_mutations == 0

    mgr.switch_tab("U_VIP", "services")
    assert mgr.get_active_tab("U_VIP") == "services"
    assert mgr.get_active_tab("U_DEFAULT_USER") == "services"
    assert mgr.get_effective_menu("U_CARE") == "richmenu-care-only"

    assert mgr.unlink_ea_user("U_VIP") == "richmenu-vip-old"
    assert mgr.unlink_ea_user("U_DEFAULT_USER") == "richmenu-channel-default"
    assert mgr.get_effective_menu("U_CARE") == "richmenu-care-only"
    assert mgr.channel_default_mutations == 0


def test_all_6_flex_sets_and_exported_fixtures():
    now_ts = 1798623600.0
    key = AccountKey("XMGlobal-MT5-Demo1", "90001234", AccountEnv.DEMO)
    acct = AccountRecord(
        account_ref="acc_fixture_01",
        owner_user_id="U_TESTER_A",
        key=key,
        ib_status=IBStatus.VERIFIED,
        snapshot=AccountSnapshot(
            ea_state="running",
            vps_state="online",
            last_heartbeat_ts=now_ts - 20,
            equity=10000.0,
            floating_pnl=10.0,
            drawdown_pct=1.2,
            open_orders=1,
            closed_lots=0.5,
            net_pnl=50.0,
            estimated_rebate_usd=12.4,
            confirmed_rebate_usd=8.2,
        ),
    )
    cmd = CommandRecord(
        command_id="cmd_000001_demo",
        nonce="placeholder_opaque_nonce_01",
        user_id="U_TESTER_A",
        account_ref=acct.account_ref,
        account_key=key,
        command_type=CommandType.PAUSE_NEW_ENTRIES,
        created_at=now_ts,
        expires_at=now_ts + 60,
        state=CommandState.ACKNOWLEDGED,
        acked_at=now_ts + 5,
    )

    flex_sets = [
        build_start_pairing_flex(pairing_code="MX-DEMO-0001", account_number="90001234", broker_server=key.broker_server, env="DEMO", now_ts=now_ts, expires_at_ts=now_ts + 300),
        build_pending_verification_flex(account=acct, ib_status=IBStatus.PENDING, now_ts=now_ts),
        build_ea_status_flex(account=acct, now_ts=now_ts),
        build_action_confirmation_flex(command=cmd, now_ts=now_ts),
        build_execution_result_flex(command=cmd, now_ts=now_ts),
        build_offline_stale_flex(account=acct, now_ts=now_ts),
    ]
    for msg in flex_sets:
        assert msg["type"] == "flex"
        assert msg["transport"] == "replyToken_only"
        assert msg["push_allowed"] is False
        assert 1 <= len(msg["altText"]) <= MAX_ALT_TEXT
        assert "****1234" in msg["altText"]
        assert "DEMO" in msg["altText"]
        assert "(TH)" in msg["meta"]["timestamp_th"]

    flex_dir = PROTO_ROOT / "fixtures" / "flex"
    for name in ("start_pairing", "pending_verification", "ea_status", "action_confirmation", "execution_result", "offline_stale"):
        data = json.loads((flex_dir / f"{name}.json").read_text(encoding="utf-8"))
        assert data["template"] == name
        assert data["transport"] == "replyToken_only"
        assert data["push_allowed"] is False

    rm_dir = PROTO_ROOT / "fixtures" / "rich_menu"
    for name in ("tab1_services", "tab2_ea"):
        data = json.loads((rm_dir / f"{name}.json").read_text(encoding="utf-8"))
        assert data["overridesChannelDefault"] is False


def test_long_thai_truncation_and_empty_data_text():
    long_thai = "ทดสอบข้อความภาษาไทยยาวมากเพื่อเช็กการตัดคำไม่ให้พัง" * 20
    truncated = safe_thai_text(long_thai, max_len=120)
    assert len(truncated) <= 120
    assert truncated.endswith("…")

    assert safe_thai_text(None) == EMPTY_DATA_TEXT
    assert safe_thai_text("   ") == EMPTY_DATA_TEXT

    empty_acct = AccountRecord(
        account_ref="acc_empty",
        owner_user_id="U_TESTER_A",
        key=AccountKey("XMGlobal-MT5-Demo1", "90001234", AccountEnv.DEMO),
        ib_status=IBStatus.VERIFIED,
        snapshot=AccountSnapshot(last_heartbeat_ts=1798623600.0),
    )
    status_flex = build_ea_status_flex(account=empty_acct, now_ts=1798623610.0)
    assert EMPTY_DATA_TEXT in json.dumps(status_flex, ensure_ascii=False)

    liff_html = (PROTO_ROOT / "liff" / "index.html").read_text(encoding="utf-8")
    liff_js = (PROTO_ROOT / "liff" / "app.js").read_text(encoding="utf-8")
    assert "http://" not in liff_html and "https://" not in liff_html
    assert EMPTY_DATA_TEXT in liff_html
    assert EMPTY_DATA_TEXT in liff_js
    assert "ห้ามบวกซ้ำ" in liff_html
    assert "สถานะ EA" in liff_html and "สถานะ VPS" in liff_html
    assert "VIP 18" in liff_html
    assert "Remote link" in liff_html

    # Preview SVGs exist and parse cleanly as XML
    import xml.etree.ElementTree as ET

    preview_dir = PROTO_ROOT / "previews"
    for svg_name in ("flex_6_states.svg", "rich_menu_2tab.svg", "liff_responsive_ab.svg"):
        svg_path = preview_dir / svg_name
        assert svg_path.exists()
        ET.fromstring(svg_path.read_text(encoding="utf-8"))


def test_retry_429_5xx_backoff_and_flex_fallback_reply_token_only():
    sleeps: list[float] = []
    calls: list[dict] = []

    def flaky_429_503(_token: str, payload: dict) -> None:
        calls.append(payload)
        if len(calls) == 1:
            raise LineSendError(429, "rate limited", retry_after_s=0.4)
        if len(calls) == 2:
            raise LineSendError(503, "unavailable")

    client = RetryableLineClient(flaky_429_503, max_retries=3, base_backoff_s=0.1, sleep_fn=sleeps.append)
    now_ts = 1798623600.0
    flex = build_start_pairing_flex(
        pairing_code="MX-TEST-1111",
        account_number="90001234",
        broker_server="XMGlobal-MT5-Demo1",
        env="DEMO",
        now_ts=now_ts,
        expires_at_ts=now_ts + 300,
    )
    res = client.reply("rt-ok", flex)
    assert res.delivered is True
    assert res.used_fallback is False
    assert res.attempts == 3
    assert sleeps == [0.4, 0.2]

    with pytest.raises(ValueError, match="replyToken-only"):
        client.reply("rt-ok", flex, push=True)

    fb_calls: list[dict] = []

    def reject_flex_only(_token: str, payload: dict) -> None:
        fb_calls.append(payload)
        if payload.get("type") == "flex":
            raise LineSendError(400, "invalid flex", flex_rejected=True)

    fb_client = RetryableLineClient(reject_flex_only, sleep_fn=sleeps.append)
    fb_res = fb_client.reply("rt-fb", flex)
    assert fb_res.used_fallback is True
    assert fb_res.payload["type"] == "text"
    assert fb_res.payload["push_allowed"] is False
    assert "[DEMO]" in fb_res.payload["text"]
    assert "****1234" in fb_res.payload["text"]

    auth_calls: list[dict] = []

    def fail_401(_token: str, payload: dict) -> None:
        auth_calls.append(payload)
        raise LineSendError(401, "unauthorized")

    auth_client = RetryableLineClient(fail_401, sleep_fn=sleeps.append)
    with pytest.raises(LineSendError, match="unauthorized"):
        auth_client.reply("rt-401", flex)
    assert len(auth_calls) == 1
