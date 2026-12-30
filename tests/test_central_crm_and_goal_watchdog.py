"""Unit tests for MoonieX Central CRM v1, Proactive Goal Engine Watchdog, 2-Tier XM Read-Only API,
Pinned Multi-Tab `shared_session` reuse, and Unified +24h/+48h LINE OA Follow-Up.

Zero real client PII or credentials (100% synthetic fixtures).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from lib.crm.central_crm import CentralCrmStore, resolve_active_skill_version
from tools import bl_comment_reply, care_inbox, care_outbox, care_runner
from tools.crm_backfill import backfill_central_crm
from tools.lunar_gateway_api import LunarGatewayService, sanitize_xm_api_lookup
from tools.lunar_goal_watchdog import (
    run_goal_watchdog,
    sanitize_exness_trade_rebate_signal,
    sanitize_xm_trade_rebate_signal,
)


def test_central_crm_cross_platform_mt5_link_and_ab_summary(tmp_path: Path) -> None:
    store = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")

    # 1. Trader starts on TikTok DM under skill variant A and submits MT5 88990011
    r1 = store.upsert_turn(
        {
            "ts": "2026-12-19T08:00:00Z",
            "platform": "tiktok_dm",
            "channel_slug": "black_liquidity",
            "platform_user_id": "@synthetic_trader_a",
            "display_name": "Trader A",
            "skill_version": "closing_2026w51_varA",
            "tutorial_video_shared_at": "2026-12-19T08:00:00Z",
            "inbound_summary": "ส่งเลขพอร์ต 88990011 ครับ",
            "outbound_summary": "รับเลขพอร์ตแล้วครับ",
            "crm_patch": {
                "broker": "xm",
                "route": "additional_account",
                "stage": "verified_active",
                "mt5_account_id": "88990011",
                "partner_code_used": "898DY",
            },
        }
    )
    assert r1["ok"] is True
    assert r1["stage"] == "verified_active"
    assert r1["waiting_for"] == "first_trade"
    assert r1["next_action_type"] == "silent_api_trade_check"
    cust_uuid = r1["customer_id"]

    # 2. Same trader messages @BL LINE OA with the same MT5 88990011 -> auto-linked by `same_mt5`!
    r2 = store.upsert_turn(
        {
            "ts": "2026-12-19T09:00:00Z",
            "platform": "line_oa",
            "channel_slug": "black_liquidity",
            "platform_user_id": "U1111222233334444synthetic",
            "display_name": "Trader A LINE",
            "skill_version": "closing_2026w51_varA",
            "crm_patch": {
                "broker": "xm",
                "stage": "verified_active",
                "mt5_account_id": "88990011",
            },
        }
    )
    assert r2["customer_id"] == cust_uuid
    assert r2["linked_by"] == "same_mt5"

    # 3. Spam/sales inquiry is excluded from real funnel conversion denominator
    store.upsert_turn(
        {
            "ts": "2026-12-19T09:10:00Z",
            "platform": "tiktok_dm",
            "channel_slug": "black_liquidity",
            "platform_user_id": "@agency_sales_bot",
            "crm_patch": {
                "blocker_code": "competitor_or_sales",
                "outcome_status": "spam_or_sales",
            },
        }
    )

    rep = store.summary()
    assert rep["ok"] is True
    assert rep["total_cases"] == 2
    assert rep["spam_or_sales_excluded"] == 1
    assert rep["cross_platform_customer_count"] == 1
    assert rep["ab_skill_versions"][0]["skill_version"] == "closing_2026w51_varA"
    assert rep["ab_skill_versions"][0]["verified_conversion_pct"] == 100.0


def test_goal_watchdog_silent_trade_to_rebate_cycle_complete_and_zero_rebate_alert(tmp_path: Path) -> None:
    store = CentralCrmStore(sqlite_path=tmp_path / "crm_goal.sqlite3")

    # Case 1: Normal XM trader verified at T0 -> trades -> D+1 rebate confirmed (`TRUE DONE`)
    store.upsert_turn(
        {
            "ts": "2026-12-15T03:00:00Z",
            "platform": "line_oa",
            "channel_slug": "black_liquidity",
            "platform_user_id": "U_SYNTH_GOOD_TRADER",
            "display_name": "Good Trader",
            "skill_version": "closing_2026w51_varB",
            "crm_patch": {
                "broker": "xm",
                "route": "additional_account",
                "stage": "verified_active",
                "mt5_account_id": "77001122",
                "partner_code_used": "898DY",
            },
        }
    )

    # Case 2: Anomaly XM trader verified at T0 -> trades, but stuck on 0% rebate plan -> alerts COO!
    store.upsert_turn(
        {
            "ts": "2026-12-15T03:00:00Z",
            "platform": "line_oa",
            "channel_slug": "black_liquidity",
            "platform_user_id": "U_SYNTH_ZERO_PLAN",
            "display_name": "Zero Plan Trader",
            "skill_version": "closing_2026w51_varB",
            "crm_patch": {
                "broker": "xm",
                "route": "new_register",
                "stage": "verified_active",
                "mt5_account_id": "77009988",
                "partner_code_used": "898DY",
            },
        }
    )

    delivered_msgs: list[dict[str, Any]] = []
    coo_alerts: list[str] = []

    def fake_deliver(**kw: Any) -> dict[str, Any]:
        delivered_msgs.append(kw)
        return {"ok": True, "platform": kw["platform"], "channel_slug": kw["channel_slug"]}

    def fake_broker_day1(*, broker: str, account_id: str) -> dict[str, Any]:
        return {
            "ok": True,
            "broker": broker,
            "found": True,
            "account_id": account_id,
            "has_traded": True,
            "partner_commission_active": True,
            "client_rebate_active": account_id == "77001122",
            "rebate_plan": "BL_AUTO" if account_id == "77001122" else "default_zero_plan",
        }

    # Day 1 (`2026-12-16T04:00:00Z`): Silent API detects first trade on both accounts (0 customer messages yet!)
    res_d1 = run_goal_watchdog(
        store,
        now_iso="2026-12-16T04:00:00Z",
        live_send=True,
        broker_signal_fn=fake_broker_day1,
        deliver_fn=fake_deliver,
        notify_coo_fn=lambda msg: (coo_alerts.append(msg) or True),
    )
    assert res_d1["first_trade_detected"] == 2
    assert len(delivered_msgs) == 0

    # Day 2 (`2026-12-17T04:05:00Z` = D+1 after 11:00 TH):
    # - 77001122 transitions to `rebate_cycle_complete` (`TRUE DONE`) + gets 1 congratulation message!
    # - 77009988 triggers `traded_but_no_rebate` + alerts COO immediately without messaging customer!
    res_d2 = run_goal_watchdog(
        store,
        now_iso="2026-12-17T04:05:00Z",
        live_send=True,
        broker_signal_fn=fake_broker_day1,
        deliver_fn=fake_deliver,
        notify_coo_fn=lambda msg: (coo_alerts.append(msg) or True),
    )
    assert res_d2["rebate_cycle_completed"] == 1
    assert res_d2["traded_but_no_rebate_alerts"] == 1
    assert len(delivered_msgs) == 1
    assert "77001122" in delivered_msgs[0]["text"]
    assert "%" not in delivered_msgs[0]["text"]
    assert len(coo_alerts) == 1
    assert "77009988" in coo_alerts[0]
    assert "traded_but_no_rebate" in coo_alerts[0]

    rep = store.summary()
    assert rep["ab_skill_versions"][0]["rebate_cycle_complete"] == 1
    assert rep["ab_skill_versions"][0]["true_revenue_conversion_pct"] == 50.0
    assert any(b["blocker_code"] == "traded_but_no_rebate" for b in rep["top_blockers"])


def test_goal_watchdog_exness_72h_tiktok_48h_closed_falls_back_to_linked_line_oa(tmp_path: Path) -> None:
    store = CentralCrmStore(sqlite_path=tmp_path / "crm_fallback.sqlite3")

    # Trader exists on both TikTok DM and LINE OA (linked via MT5)
    store.upsert_turn(
        {
            "ts": "2026-12-15T10:00:00Z",
            "platform": "line_oa",
            "channel_slug": "black_liquidity",
            "platform_user_id": "U_LINKED_LINE_TRADER",
            "display_name": "Linked Trader",
            "crm_patch": {"broker": "exness", "stage": "qualifying", "mt5_account_id": "55443322"},
        }
    )
    store.upsert_turn(
        {
            "ts": "2026-12-15T11:00:00Z",
            "platform": "tiktok_dm",
            "channel_slug": "black_liquidity",
            "platform_user_id": "@linked_tiktok_trader",
            "display_name": "Linked Trader",
            "crm_patch": {
                "broker": "exness",
                "route": "change_partner",
                "stage": "steps_sent",
                "blocker_code": "exness_pending_3d_approval",
                "exness_approval_status": "pending_3d",
                "mt5_account_id": "55443322",
            },
        }
    )

    attempts: list[tuple[str, str]] = []

    def fake_deliver(**kw: Any) -> dict[str, Any]:
        attempts.append((kw["platform"], kw["platform_user_id"]))
        if kw["platform"] == "tiktok_dm":
            return {"ok": False, "error": "tiktok_48h_window_closed", "code": "tiktok_48h_window_closed"}
        return {"ok": True, "platform": "line_oa", "channel_slug": kw["channel_slug"]}

    # At +73h (`2026-12-18T12:30:00Z`), TikTok 48h window is closed -> Watchdog seamlessly delivers via LINE OA!
    res = run_goal_watchdog(
        store,
        now_iso="2026-12-18T12:30:00Z",
        live_send=True,
        deliver_fn=fake_deliver,
    )
    assert res["proactive_messages_sent"] == 1
    assert res["cross_platform_fallbacks"] == 1
    assert attempts == [
        ("tiktok_dm", "@linked_tiktok_trader"),
        ("line_oa", "U_LINKED_LINE_TRADER"),
    ]


def test_sanitize_broker_signals_never_leak_pct_or_commission() -> None:
    ex = sanitize_exness_trade_rebate_signal(
        "11223344",
        [{"client_account": "11223344", "volume_lots": "1.25", "reward": "12.50"}],
        [{"client_account": "11223344", "rebate_group": "BL_VIP", "percentage": 50}],
        [{"client_account": "11223344", "volume_lots": "1.25", "status": "PAID", "rebate_amount": "6.25"}],
    )
    assert ex["has_traded"] is True
    assert ex["partner_commission_active"] is True
    assert ex["client_rebate_active"] is True
    dumped_ex = json.dumps(ex)
    assert "12.50" not in dumped_ex and "6.25" not in dumped_ex and "%" not in dumped_ex

    xm_zero = sanitize_xm_trade_rebate_signal(
        "99887766",
        [{"traderId": "99887766", "lots": 2.0, "affiliateCommission": 18.0, "autoRebateCommission": 0.0, "rebatePlan": "Default 0%"}],
    )
    assert xm_zero["has_traded"] is True
    assert xm_zero["partner_commission_active"] is True
    assert xm_zero["client_rebate_active"] is False
    assert "%" not in json.dumps(xm_zero)

    xm_api = sanitize_xm_api_lookup(
        "99887766",
        [{"traderId": "99887766", "accountType": "Ultra Low Standard", "campaign": "Mooniex (BlackLiquidity)", "commission": 99.5, "rebatePct": "90%"}],
    )
    assert xm_api["found"] is True
    assert "99.5" not in json.dumps(xm_api) and "%" not in json.dumps(xm_api)


def test_line_oa_followup_batch_24h_48h_max2_and_skips_mooniex_rebate(tmp_path: Path) -> None:
    # 1. @BL onboarding thread gets +24h round 1 and +48h round 2, capped at 2
    bl_db = tmp_path / "care_bl.db"
    t0 = datetime(2026, 12, 19, 4, 0, 0, tzinfo=timezone.utc)  # 11:00 TH
    conn, outbox, _ = care_outbox.open_runtime(bl_db, account_slug="black_liquidity")
    try:
        care_runner._ensure_auxiliary_tables(conn)
        outbox.set_flag(care_outbox.SENDER_ENABLED_FLAG, "true")
        care_runner.record_care_outbound_for_followup(
            conn,
            customer_id="U_BL_FOLLOWUP_1",
            display_name="BL Customer",
            out_texts=["ส่งเลข MT5 มาเช็กได้เลยครับ", "1076642734510546315"],
            now_utc=t0,
        )
    finally:
        conn.close()

    drained: list[str] = []

    def fake_drain(**kw: Any) -> dict[str, Any]:
        drained.append(str(kw.get("account_slug", "black_liquidity")))
        return {"ok": True, "sent": 1}

    def fake_read_oa(*args: Any, **kw: Any) -> dict[str, Any]:
        return {"ok": True, "last_direction": "out", "messages": [{"side": "self", "text": "1076642734510546315"}]}

    # At +25h -> sends round 1
    r_25h = care_runner.run_line_oa_followup_batch(
        db_path=bl_db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        read_oa_fn=fake_read_oa,
        drain_fn=fake_drain,
        clock_fn=lambda: t0 + timedelta(hours=25),
    )
    assert r_25h["followed_up_count"] == 1
    assert r_25h["checked"][0]["followup_count_after"] == 1

    # At +74h (49h after round 1 >= 48h) -> sends round 2
    r_74h = care_runner.run_line_oa_followup_batch(
        db_path=bl_db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        read_oa_fn=fake_read_oa,
        drain_fn=fake_drain,
        clock_fn=lambda: t0 + timedelta(hours=74),
    )
    assert r_74h["followed_up_count"] == 1
    assert r_74h["checked"][0]["followup_count_after"] == 2

    # At +130h -> strictly capped at 2 (0 sent!)
    r_130h = care_runner.run_line_oa_followup_batch(
        db_path=bl_db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        read_oa_fn=fake_read_oa,
        drain_fn=fake_drain,
        clock_fn=lambda: t0 + timedelta(hours=130),
    )
    assert r_130h["followed_up_count"] == 0

    # 2. @mooniex Rebate inquiry is held/skipped 100% when hold_mooniex_rebate_cases=True
    mn_db = tmp_path / "care_mn.db"
    conn_m, outbox_m, _ = care_outbox.open_runtime(mn_db, account_slug="mooniex")
    try:
        care_runner._ensure_auxiliary_tables(conn_m)
        outbox_m.set_flag(care_outbox.SENDER_ENABLED_FLAG, "true")
        conn_m.execute(
            "INSERT INTO care_queue(customer_id, display_name, text, media, received_at) VALUES (?, ?, ?, '[]', ?)",
            ("U_MN_REBATE_1", "MoonieX Rebate", "เช็คยอดรีเบตเดือนนี้ให้หน่อยครับ", t0.isoformat()),
        )
        conn_m.commit()
        care_runner.record_care_outbound_for_followup(
            conn_m,
            customer_id="U_MN_REBATE_1",
            display_name="MoonieX Rebate",
            out_texts=["เดี๋ยวแอดมินตรวจสอบให้นะครับ"],
            now_utc=t0,
        )
    finally:
        conn_m.close()

    r_mn = care_runner.run_line_oa_followup_batch(
        db_path=mn_db,
        account_slug="mooniex",
        live_send=True,
        force_outside_hours=True,
        hold_mooniex_rebate_cases=True,
        read_oa_fn=fake_read_oa,
        drain_fn=fake_drain,
        clock_fn=lambda: t0 + timedelta(hours=30),
    )
    assert r_mn["followed_up_count"] == 0


def test_care_inbox_reuses_pinned_shared_session_without_sync_playwright() -> None:
    from lib.care.channels import get_channel_profile
    from tools.bl_line_oa.engine import plan_bl_line_oa_turn

    class FakePage:
        url = "https://chat.line.biz/U615a2d1b2d5b7f400729095b12606760"

        def wait_for_timeout(self, ms: int) -> None:
            self.waited = ms

    class FakeDriver:
        def __init__(self, pg: FakePage) -> None:
            self._page = pg

    class FakeSharedSession:
        def __init__(self) -> None:
            self.switched: list[str] = []
            self.page = FakePage()

        def switch_channel(self, profile: Any) -> tuple[FakeDriver, float]:
            # Matches real PinnedMultiTabLineOaSession.switch_channel -> (WinboxPlaywrightDriver, switch_ms)
            self.switched.append(profile.account_slug)
            return FakeDriver(self.page), 12.5

    sess = FakeSharedSession()
    with care_inbox._open_or_reuse_oa_page(
        get_channel_profile("black_liquidity"),
        shared_session=sess,
    ) as (page, reachable):
        assert page is sess.page
        assert reachable is True
        page.wait_for_timeout(400)
        assert page.waited == 400
    assert sess.switched == ["black_liquidity"]

    # Bare thank-you sticker after admin reply MUST stay read-silent ('skip'), NOT escalate to COO!
    dec_sticker = plan_bl_line_oa_turn(
        [
            {"direction": "in", "text": "สนใจย้ายพาร์ทเนอร์ Exness ครับ", "kind": "text"},
            {"direction": "out", "text": "1076642734510546315", "kind": "text"},
            {"direction": "in", "text": "", "kind": "sticker"},
        ]
    )
    assert dec_sticker.action == "skip"
    assert dec_sticker.stage == "bare_sticker_silent"

    turn_mn = care_runner.invoke_care_llm_turn(
        customer_id="U_GOD_STICKER",
        display_name="GOD",
        history_data={"messages": [{"direction": "out", "text": "ยินดีครับ", "kind": "text"}]},
        events_data=[{"message_type": "sticker", "payload": {"text": ""}}],
        media_dir=Path("/tmp"),
        media_files=[],
        account_slug="mooniex",
    )
    assert turn_mn["action"] == "skip"
    assert turn_mn["reason"] == "bare_sticker_silent"


def test_bl_comment_reply_default_inbox_is_a_real_file_not_a_fixture() -> None:
    path = bl_comment_reply.DEFAULT_INBOX
    assert "tests" not in path.relative_to(bl_comment_reply.ROOT).parts
    assert bl_comment_reply.parse_inbox_blocks(path.read_text(encoding="utf-8"))


def test_crm_backfill_suppresses_watchdog_on_mooniex_rebate_cases(tmp_path: Path) -> None:
    mn_db = tmp_path / "care_runtime.db"
    conn = sqlite3.connect(str(mn_db))
    conn.executescript(
        """
        CREATE TABLE care_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT,
            display_name TEXT,
            text TEXT,
            received_at TEXT
        );
        """
    )
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    conn.execute(
        "INSERT INTO care_queue(customer_id, display_name, text, received_at) VALUES (?, ?, ?, ?)",
        ("U_REBATE_HOLD", "VIP Rebate Client", "ตามยอดรีเบต XM ครับ", now_iso),
    )
    conn.commit()
    conn.close()

    crm = CentralCrmStore(sqlite_path=tmp_path / "backfilled_crm.sqlite3")
    res = backfill_central_crm(
        crm,
        bl_dm_db=tmp_path / "missing_bl.sqlite3",
        care_bl_db=tmp_path / "missing_care_bl.sqlite3",
        care_mooniex_db=mn_db,
        skill_version=resolve_active_skill_version(),
    )
    assert res["ok"] is True
    assert res["line_oa_mooniex"]["upserted"] == 1
    assert crm.list_due_goal_cases(now_iso="2027-01-01T00:00:00Z") == []


def test_gateway_crm_and_watchdog_endpoints(tmp_path: Path) -> None:
    crm = CentralCrmStore(sqlite_path=tmp_path / "gw_crm.sqlite3")
    svc = LunarGatewayService(
        api_key="test-gateway-secret-key-123456",
        proposals_db=tmp_path / "props.db",
        crm_store=crm,
        goal_watchdog_fn=lambda store, **kw: {"ok": True, "due_inspected": 0, "live_send": kw["live_send"]},
    )
    hdr = {"X-Lunar-Gateway-Key": "test-gateway-secret-key-123456"}

    st_up, body_up = svc.dispatch(
        "POST",
        "/internal/crm/upsert-turn",
        hdr,
        {
            "platform": "tiktok_dm",
            "channel_slug": "black_liquidity",
            "platform_user_id": "@gw_test_user",
            "crm_patch": {"broker": "exness", "stage": "steps_sent"},
        },
    )
    assert st_up == 200 and body_up["ok"] is True

    st_sum, body_sum = svc.dispatch("GET", "/internal/crm/summary", hdr)
    assert st_sum == 200 and body_sum["total_cases"] == 1

    st_wd, body_wd = svc.dispatch("POST", "/internal/lunar/watchdog/run", hdr, {"live_send": False})
    assert st_wd == 200 and body_wd["ok"] is True and body_wd["live_send"] is False


def test_tiktok_message_requests_unread_zero_inspected_and_tutorial_video_dedup(tmp_path: Path) -> None:
    from tools.bl_dm.browser import DmMessage, ThreadState
    from tools.bl_dm.cli import run_defense, should_inspect_inbox_row
    from tools.bl_dm.intent import load_config
    from tools.bl_dm.ledger import DMLedger

    with DMLedger(tmp_path / "dm_state") as ledger:
        # 1. Message Requests row with unread=False and 0 outbound replies MUST be inspected & accepted!
        req_row = {
            "conv_id": "req-001",
            "handle": "synth_req_trader",
            "folder": "requests",
            "unread": False,
            "preview_text": "สนใจย้ายพาร์ทเนอร์ Exness ครับ",
        }
        assert should_inspect_inbox_row(req_row, ledger) is True

        # 2. Image DM with unreadable/empty unblur sends @484hmkqs LINE OA fallback instead of freezing silent!
        sent_bubbles: list[list[str]] = []
        shared_videos: list[tuple[str, str]] = []

        class _StubVisionAndVideoBrowser:
            dry_run = False

            def read_conversation(self, cid: str, *, allow_unread: bool = False, folder: str = "auto") -> ThreadState:
                if cid == "img-001":
                    return ThreadState(
                        handle="synth_img_trader",
                        conv_id=cid,
                        folder="inbox",
                        exists=True,
                        messages=[DmMessage(direction="in", text="", kind="image", has_image=True)],
                    )
                return ThreadState(
                    handle="synth_req_trader",
                    conv_id=cid,
                    folder="requests",
                    exists=True,
                    messages=[DmMessage(direction="in", text="ขอเลขกระเป๋าพาร์ทเนอร์ Exness ครับ", kind="text")],
                )

            def unblur_and_capture_latest_peer_images(self, cid: str, **kw: Any) -> list[Path]:
                return []

            def reply_conversation(self, cid: str, parts: list[str], *, folder: str = "auto", **kw: Any) -> dict[str, Any]:
                sent_bubbles.append(list(parts))
                return {"conv_id": cid, "handle": "synth_trader", "parts": parts, "sent_parts": len(parts), "status": "sent"}

            def share_video_to_dm(self, video_url: str, handle: str, **kw: Any) -> dict[str, Any]:
                shared_videos.append((handle, video_url))
                return {"ok": True, "shared": True, "reason": "shared_live"}

        cfg = load_config()
        out = run_defense(
            [],
            ledger=ledger,
            config=cfg,
            browser=_StubVisionAndVideoBrowser(),  # type: ignore[arg-type]
            private_vars={"exness_partner_id": "1076642734510546315", "line_oa_basic_id": "@484hmkqs"},
            live=True,
            conv_targets=[
                {"conv_id": "img-001", "handle": "synth_img_trader", "folder": "inbox", "unread": True, "preview_text": "[image]"},
                req_row,
            ],
            engine="lunar",
        )
        assert len(out["handled"]) == 2
        assert any("@484hmkqs" in "\n".join(b) for b in sent_bubbles)
        # `#160`: Turn 1 in folder='requests' sends exactly 1 Friend-First bubble (no 1076642734510546315 yet)
        req_turn1_bubbles = [b for b in sent_bubbles if "สวัสดีครับ" in "\n".join(b) and "Exness" in "\n".join(b)]
        assert len(req_turn1_bubbles) == 1 and len(req_turn1_bubbles[0]) == 1
        assert not any("1076642734510546315" in b for b in sent_bubbles)
        assert len(shared_videos) == 0

        # Round 2: customer replies 'ใช้ครับ' and thread moves to folder='inbox' -> sends partner ID + share_video
        class _StubTurn2InboxBrowser(_StubVisionAndVideoBrowser):
            def read_conversation(self, cid: str, *, allow_unread: bool = False, folder: str = "auto") -> ThreadState:
                return ThreadState(
                    handle="synth_req_trader",
                    conv_id=cid,
                    folder="inbox",
                    exists=True,
                    messages=[
                        DmMessage(direction="in", text="ขอเลขกระเป๋าพาร์ทเนอร์ Exness ครับ", kind="text"),
                        DmMessage(direction="out", text=req_turn1_bubbles[0][0], kind="text"),
                        DmMessage(direction="in", text="ใช้ครับ", kind="text"),
                    ],
                )

        out2 = run_defense(
            [],
            ledger=ledger,
            config=cfg,
            browser=_StubTurn2InboxBrowser(),  # type: ignore[arg-type]
            private_vars={"exness_partner_id": "1076642734510546315", "line_oa_basic_id": "@484hmkqs"},
            live=True,
            conv_targets=[
                {"conv_id": req_row["conv_id"], "handle": "synth_req_trader", "folder": "inbox", "unread": True, "preview_text": "ใช้ครับ"},
            ],
            engine="lunar",
        )
        assert len(out2["handled"]) == 1
        assert any("1076642734510546315" in b for b in sent_bubbles)
        assert len(shared_videos) == 1
        assert ledger.has_shared_tutorial_video("synth_req_trader") is True


def test_ceo_1823_public_comment_code_cap_zero_code_word_1st_strike_and_pct_rule(tmp_path: Path, monkeypatch: Any) -> None:
    from tools.bl_dm.lunar import plan_lunar_turn
    from tools.desktop_ops.ledger import Ledger

    # 1. Public comment code cap <= 2 per video clip + XM bare '898DY' (zero 'code'/'โค้ด')
    assert bl_comment_reply.public_text_problems(
        "XM ใส่ code นี้ครับ : 898DY",
        needs_inbox=False,
        allow_public_partner_code=True,
    ) != []
    assert bl_comment_reply.public_text_problems(
        "898DY",
        needs_inbox=False,
        allow_public_partner_code=True,
    ) == []
    assert bl_comment_reply.public_text_problems(
        "เลขนี้นะครับ : 1076642734510546315",
        needs_inbox=False,
        allow_public_partner_code=True,
    ) == []

    ledger = Ledger(tmp_path / "comment_ledger.sqlite3")
    comments = [
        bl_comment_reply.Comment(comment_id="c1", author="u1", text="ขอเลขพาร์ทเนอร์ Exness หน่อยครับ", item_id="77001", liked=False),
        bl_comment_reply.Comment(comment_id="c2", author="u2", text="ขอรหัส XM ด้วยครับ", item_id="77001", liked=False),
        bl_comment_reply.Comment(comment_id="c3", author="u3", text="ขอเลขพาร์ทเนอร์หน่อยครับ", item_id="77001", liked=False),
        bl_comment_reply.Comment(comment_id="c4", author="u4", text="คืนกี่ % ครับ", item_id="77001", liked=False),
    ]
    decisions = [bl_comment_reply.Decision(c, "keyword", "matched", intent="rebate") for c in comments]
    props = bl_comment_reply.propose(
        decisions,
        writer=bl_comment_reply.TemplateWriter(),
        ledger=ledger,
        account="black_liquidity",
        blocks=[],
        clip=None,
        clip_title="clip-77001",
    )
    assert "1076642734510546315" in props[0].reply
    assert props[0].is_public_code_reply is True
    assert props[1].reply in ("898DY", "898DY ครับ")
    assert "code" not in props[1].reply.lower() and "โค้ด" not in props[1].reply
    assert props[1].is_public_code_reply is True
    # 3rd code request on the same video clip MUST fall back to normal Inbox invite (cap=2)!
    assert props[2].is_public_code_reply is False
    assert "inbox" in props[2].reply.lower()
    # '%' question in public comment asks existing rate first + invites to inbox with 0 '%'
    assert "%" not in props[3].reply
    assert "ปกติ" in props[3].reply and "inbox" in props[3].reply.lower()

    # 2. 1st-strike TikTok warning ('จำกัดการมองเห็นความคิดเห็น') trips kill-switch + captures screenshot + notifies COO!
    coo_warnings: list[dict[str, Any]] = []
    monkeypatch.setattr(
        bl_comment_reply,
        "notify_coo_tiktok_warning",
        lambda **kw: coo_warnings.append(kw) or True,
    )

    class _WarningDriver:
        def limit_notice(self) -> str | None:
            return "จำกัดการมองเห็นความคิดเห็น - พฤติกรรมการสแปมและหลอกลวง"

        def capture_warning_screenshot(self, out_path: Path) -> str:
            out_path.write_bytes(b"PNG")
            return str(out_path)

        def page_changed_under_us(self) -> bool:
            return False

    live_res = bl_comment_reply.run_live(
        props[:1],
        _WarningDriver(),  # type: ignore[arg-type]
        ledger,
        account="black_liquidity",
        state_dir=tmp_path,
        recover=False,
    )
    assert live_res.stopped == "tiktok_limit_notice"
    assert bl_comment_reply.is_public_code_disabled(ledger, "black_liquidity") is True
    assert len(coo_warnings) == 1
    assert coo_warnings[0]["screenshot_path"].endswith(".png")

    # 3. Inbox '%' ask-first rule + higher-rate non-push + never-received high-spread-share explanation
    d_ask = plan_lunar_turn([{"side": "peer", "text": "ของช่องคืนกี่ % ครับ"}])
    assert d_ask.stage == "kb_rate_pct_ask_first"
    assert "%" not in d_ask.reply_text
    assert "ปกติเคยได้รับเงินคืนอยู่ประมาณเท่าไหร่ครับ" in d_ask.reply_text

    d_high = plan_lunar_turn(
        [
            {"side": "peer", "text": "คืนกี่ % ครับ"},
            {"side": "self", "text": d_ask.reply_text},
            {"side": "peer", "text": "ปกติได้อยู่ 90% ครับ"},
        ]
    )
    assert d_high.stage == "kb_rate_pct_keep_higher_existing"
    assert "ใช้ที่เดิมต่อได้เลย" in d_high.reply_text

    d_never = plan_lunar_turn(
        [
            {"side": "peer", "text": "คืนกี่ % ครับ"},
            {"side": "self", "text": d_ask.reply_text},
            {"side": "peer", "text": "ยังไม่เคยรับมาก่อนเลยครับ"},
        ]
    )
    assert d_never.stage == "kb_rate_pct_explain_high_spread_share"
    assert "%" not in d_never.reply_text
    assert "สัดส่วนที่สูงมากของค่าสเปรดทั้งหมด" in d_never.reply_text




def test_goal_watchdog_without_live_send_changes_nothing_and_the_live_run_still_sends(tmp_path: Path) -> None:
    store = CentralCrmStore(sqlite_path=tmp_path / "crm_dry.sqlite3")
    for uid, patch in (
        ("@waits_for_mail", {"broker": "exness", "route": "change_partner", "stage": "steps_sent",
                             "blocker_code": "exness_pending_3d_approval", "exness_approval_status": "pending_3d"}),
        ("@waits_for_trade", {"broker": "exness", "stage": "verified_active", "mt5_account_id": "55443322"}),
    ):
        store.upsert_turn({"ts": "2026-12-15T11:00:00Z", "platform": "tiktok_dm",
                           "channel_slug": "black_liquidity", "platform_user_id": uid,
                           "display_name": uid, "crm_patch": patch})
    now = "2026-12-20T12:30:00Z"
    before = store.list_due_goal_cases(now_iso=now, limit=10)
    assert len(before) == 2
    alerts: list[str] = []
    signal = lambda **kw: {"ok": True, "lots": 1.0, "traded": True, "rebate_active": False}  # noqa: E731
    dry = run_goal_watchdog(store, now_iso=now, live_send=False, broker_signal_fn=signal,
                            notify_coo_fn=lambda body: alerts.append(body) or True)
    assert dry["ok"] is True and dry["live_send"] is False
    assert dry["due_inspected"] == 2 and dry["errors"] == 0 and dry["proactive_messages_sent"] >= 1
    assert store.list_due_goal_cases(now_iso=now, limit=10) == before
    assert alerts == []

    sent: list[str] = []

    def deliver(**kw: Any) -> dict[str, Any]:
        sent.append(kw["platform_user_id"])
        return {"ok": True}

    run_goal_watchdog(store, now_iso=now, live_send=True, broker_signal_fn=signal, deliver_fn=deliver)
    assert "@waits_for_mail" in sent
    assert store.list_due_goal_cases(now_iso=now, limit=10) != before


def test_goal_watchdog_tells_one_person_with_two_cases_once_and_checks_only_writes_no_followup() -> None:
    base = {"customer_id": "same-person", "channel_slug": "black_liquidity", "broker": "exness",
            "mt5_account_id": "55443322", "stage": "verified_active", "waiting_for": "first_trade",
            "next_action_type": "silent_api_trade_check", "verified_at": "2026-12-10T00:00:00Z", "followup_count": 0}
    cases = [{**base, "case_id": "a", "platform": "line_oa", "platform_user_id": "U1"},
             {**base, "case_id": "b", "platform": "line_oa", "platform_user_id": "U2"},
             {**base, "case_id": "c", "platform": "tiktok_dm", "platform_user_id": "@x", "customer_id": "other",
              "next_action_type": "dm_followup"}]
    turns: list[dict[str, Any]] = []

    class Store:
        def list_due_goal_cases(self, **_kw: Any) -> list[dict[str, Any]]:
            return cases

        def upsert_turn(self, turn: Any) -> dict[str, Any]:
            turns.append(dict(turn))
            return {}

    sent: list[str] = []

    def deliver(**kw: Any) -> dict[str, Any]:
        sent.append(kw["platform_user_id"])
        return {"ok": True}

    res = run_goal_watchdog(Store(), now_iso="2026-12-20T12:30:00Z", live_send=True,
                            broker_signal_fn=lambda **_kw: {"ok": True, "has_traded": False}, deliver_fn=deliver)
    assert sent == ["U1", "@x"] and res["proactive_messages_sent"] == 2
    # The second case is closed for this nudge too, so it does not go out tomorrow.
    assert [(t["platform_user_id"], t["followup_count"]) for t in turns][:2] == [("U1", 1), ("U2", 1)]

    sent.clear()
    turns.clear()
    res = run_goal_watchdog(Store(), now_iso="2026-12-20T12:30:00Z", checks_only=True, live_send=True,
                            broker_signal_fn=lambda **_kw: {"ok": True, "has_traded": False}, deliver_fn=deliver)
    assert sent == [] and res["due_inspected"] == 2 and res["silent_rescheduled"] == 2
    assert {t["action"] for t in turns} == {"silent_reschedule"}


def test_goal_watchdog_line_message_needs_the_real_record(tmp_path: Path) -> None:
    from tools.lunar_goal_watchdog import _default_deliver_message

    res = _default_deliver_message(platform="line_oa", channel_slug="black_liquidity", platform_user_id="U1",
                                   display_name="x", text="สวัสดีครับ", live_send=True, care_state_dir=tmp_path)
    assert res["code"] == "no_line_record" and list(tmp_path.iterdir()) == []


def test_line_oa_followup_batch_opens_relay_on_logout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bl_db = tmp_path / "care_bl_logout.db"
    t0 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    conn, outbox, _ = care_outbox.open_runtime(bl_db, account_slug="black_liquidity")
    try:
        care_runner._ensure_auxiliary_tables(conn)
        outbox.set_flag(care_outbox.SENDER_ENABLED_FLAG, "true")
        care_runner.record_care_outbound_for_followup(
            conn,
            customer_id="U_BL_LOGOUT_1",
            display_name="BL Logout",
            out_texts=["สวัสดีครับ"],
            now_utc=t0,
        )
    finally:
        conn.close()

    relay_calls: list[int] = []
    monkeypatch.setattr(care_runner, "_auto_open_winbox_oa_relay_request", lambda: relay_calls.append(1))
    res = care_runner.run_line_oa_followup_batch(
        db_path=bl_db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        read_oa_fn=lambda *args, **kw: {"ok": True, "last_direction": "out"},
        drain_fn=lambda **_kw: {"ok": True, "outcomes": {"1": "deferred_logged_out"}},
        clock_fn=lambda: t0 + timedelta(hours=25),
    )
    assert res["followed_up_count"] == 1
    assert relay_calls == [1]
