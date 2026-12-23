"""Offline unit tests for the Unified Care 2-Gear Engine, Gemini->OpenRouter LLM Client,
Tab-Safe Multi-Account OA Driver (`@mooniex` & `@484hmkqs`), and 20-Minute Gear-2 Holdtime.

Covers CEO Architecture Order (2026-12-18 16:42 TH):
1. Gemini API primary -> OpenRouter API fallback -> 0.80 confidence gate (ZERO `agy` CLI).
2. Unified Care 2-Gear multi-account isolation (`mooniex` vs `black_liquidity`), strict BL brand
   isolation, tab isolation protecting `@mooniex` Tab 0, `.chat-reverse` `already_replied` safety,
   and cropped screenshot escalation to COO (`project_head-164a50c1`).
3. 20-minute `standby_until` Gear-2 0-token watcher loop & holdtime extension on both Care
   (`tools/care_runner.py`) and BL TikTok DM (`tools/bl_dm`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
from typing import Any
import urllib.error

from lib.care.browser_sender import manual_reenable_sender, select_or_open_oa_tab
from lib.care.channels import BLACK_LIQUIDITY_PROFILE, MOONIEX_PROFILE, get_channel_profile
from lib.care.llm_client import generate_care_decision
from tools import care_outbox, care_runner
from tools.bl_dm.browser import DmMessage, ThreadState
from tools.bl_dm.cli import run_defense, run_two_gear_defense_loop
from tools.bl_dm.intent import load_config
from tools.bl_dm.ledger import DMLedger


def test_zero_agy_cli_in_care_runner():
    """Rule 1: `agy` CLI binary lookup and `subprocess` invocation are completely removed."""
    assert not hasattr(care_runner, "_find_agy_bin")
    assert "subprocess" not in vars(care_runner)


def test_gemini_primary_multimodal_and_openrouter_fallback(tmp_path: Path):
    img_path = tmp_path / "chart.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

    calls: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def fake_gemini_ok(url: str, headers: Any, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        calls.append((url, dict(headers), payload))
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "action": "reply",
                                        "confidence": 0.94,
                                        "bubbles": ["สวัสดีครับ มีอะไรให้แอดมินดูแลแจ้งได้เลยครับ"],
                                        "reason": "greeting",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ]
        }

    dec = generate_care_decision(
        system_prompt="SYS",
        user_prompt="USER",
        media_files=[img_path],
        env={"GEMINI_API_KEY": "gem-secret-test-key", "OPENROUTER_WORKER_API_KEY": "or-secret-test-key"},
        http_post_fn=fake_gemini_ok,
    )
    assert dec["action"] == "reply"
    assert dec["_provider"] == "gemini"
    assert dec["_model_used"] == "gemini:gemini-3-flash-preview"
    assert len(calls) == 1
    called_url, called_headers, called_payload = calls[0]
    assert "gem-secret-test-key" not in called_url
    assert called_headers["x-goog-api-key"] == "gem-secret-test-key"
    parts = called_payload["contents"][0]["parts"]
    assert len(parts) == 2 and "inlineData" in parts[1]
    assert parts[1]["inlineData"]["mimeType"] == "image/png"

    fallback_calls: list[str] = []

    def fake_gemini_429_then_openrouter(url: str, headers: Any, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        fallback_calls.append(url)
        if "generativelanguage.googleapis.com" in url:
            raise urllib.error.HTTPError(
                url=url,
                code=429,
                msg="Too Many Requests",
                hdrs=None,  # type: ignore[arg-type]
                fp=io.BytesIO(b'{"error":"RESOURCE_EXHAUSTED gem-secret-test-key"}'),
            )
        assert url == "https://openrouter.ai/api/v1/chat/completions"
        assert headers["Authorization"] == "Bearer or-secret-test-key"
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "action": "reply",
                                "confidence": 0.91,
                                "bubbles": ["รับทราบครับ แจ้งรายละเอียดเพิ่มเติมได้เลยครับ"],
                                "reason": "openrouter_ok",
                            },
                            ensure_ascii=False,
                        )
                    }
                }
            ]
        }

    fb_dec = generate_care_decision(
        system_prompt="SYS",
        user_prompt="USER",
        media_files=[img_path],
        env={"GEMINI_API_KEY": "gem-secret-test-key", "OPENROUTER_WORKER_API_KEY": "or-secret-test-key"},
        http_post_fn=fake_gemini_429_then_openrouter,
    )
    assert fb_dec["action"] == "reply"
    assert fb_dec["_provider"] == "openrouter"
    assert len(fallback_calls) == 2
    assert "gem-secret-test-key" not in fb_dec.get("_fallback_from", "")
    assert "<REDACTED>" in fb_dec.get("_fallback_from", "")


def test_low_confidence_reply_converts_to_escalation():
    """Rule 1 Zero-Guessing Gate: any reply with confidence < 0.80 converts to `action='escalate'`."""

    def fake_low_conf(url: str, headers: Any, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "action": "reply",
                                        "confidence": 0.55,
                                        "bubbles": ["น่าจะได้นะครับ"],
                                        "reason": "unsure_about_policy",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ]
        }

    dec = generate_care_decision(
        system_prompt="SYS",
        user_prompt="USER",
        env={"GEMINI_API_KEY": "gem-key"},
        http_post_fn=fake_low_conf,
    )
    assert dec["action"] == "escalate"
    assert dec["bubbles"] == []
    assert "low_confidence(0.55<0.80):unsure_about_policy" in dec["reason"]


def test_tab_isolation_never_disturbs_mooniex_tab():
    """Rule 2: Operating BLACK LIQUIDITY (`U99c5594629de944663aedf8a57396c14`) never navigates or closes
    `@mooniex` Tab 0 (`U1434fa89bc696a8ba3e84e6fd6f8e70b`)."""

    class FakePage:
        def __init__(self, url: str):
            self.url = url
            self.navigated: list[str] = []
            self.closed = False
            self.viewport = None

        def goto(self, url: str, timeout: int = 45000):
            self.url = url
            self.navigated.append(url)

        def wait_for_timeout(self, ms: int):
            pass

        def set_viewport_size(self, vp: dict[str, int]):
            self.viewport = vp

        def close(self):
            self.closed = True

    mooniex_tab = FakePage(f"https://chat.line.biz/{MOONIEX_PROFILE.bot_id}/chat/Uabcdef0123456789abcdef0123456789")

    class FakeCtx:
        def __init__(self):
            self.pages = [mooniex_tab]

        def new_page(self) -> FakePage:
            pg = FakePage("about:blank")
            self.pages.append(pg)
            return pg

    ctx = FakeCtx()
    bl_page, created_new = select_or_open_oa_tab(
        ctx,
        bot_id=BLACK_LIQUIDITY_PROFILE.bot_id,
        oa_chat_url=BLACK_LIQUIDITY_PROFILE.oa_chat_url,
    )
    assert created_new is True
    assert bl_page is not mooniex_tab
    assert mooniex_tab.navigated == []
    assert mooniex_tab.closed is False
    assert bl_page.url == BLACK_LIQUIDITY_PROFILE.oa_chat_url

    bl_page_again, created_again = select_or_open_oa_tab(
        ctx,
        bot_id=BLACK_LIQUIDITY_PROFILE.bot_id,
        oa_chat_url=BLACK_LIQUIDITY_PROFILE.oa_chat_url,
    )
    assert created_again is False
    assert bl_page_again is bl_page
    assert len(ctx.pages) == 2


def test_unified_care_black_liquidity_brand_isolation_and_already_replied_skip(tmp_path: Path, monkeypatch):
    """Rule 2: `account_slug='black_liquidity'` skips threads ending with admin `out` bubble (`0` duplicate sends),
    delivers BL Exness/XM links with 0 MoonieX brand leak, and holds/escalates brand leaks or MT5 checks with screenshot."""
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda *a, **k: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda *a, **k: None)

    bl_db = tmp_path / "care_bl_runtime.db"
    conn0, outbox0, _ = care_outbox.open_runtime(bl_db, account_slug="black_liquidity")
    manual_reenable_sender(outbox0, operator_id="offline-test")
    conn0.close()

    escalations: list[dict[str, Any]] = []
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **kw: escalations.append(kw) or True)
    drains: list[dict[str, Any]] = []

    oa_threads = [
        {"name": "Trader Answered", "unread": 0, "time": "16.24 น.", "preview": "ส่งเลข MT5 มาเช็กได้เลยครับ"},
        {"name": "Trader Exness Link", "unread": 1, "time": "16.30 น.", "preview": "มาขอลิงก์สมัคร Exness ครับ"},
    ]
    oa_chats = {
        "Trader Answered": {
            "ok": True,
            "chat": "Trader Answered",
            "chat_id": "U11111111111111111111111111111111",
            "text": "มาขอลิงก์ครับ\nส่งลิงก์ให้แล้วครับ",
            "last_direction": "out",
            "last_message_id": "m-out-1",
            "messages": [
                {"direction": "in", "msg_id": "m-in-1", "kind": "text", "text": "มาขอลิงก์ครับ", "time": "16.20 น."},
                {"direction": "out", "msg_id": "m-out-1", "kind": "text", "text": "ส่งลิงก์ให้แล้วครับ", "time": "16.24 น."},
            ],
        },
        "Trader Exness Link": {
            "ok": True,
            "chat": "Trader Exness Link",
            "chat_id": "U22222222222222222222222222222222",
            "text": "มาขอลิงก์สมัคร Exness ครับ",
            "last_direction": "in",
            "last_message_id": "m-in-2",
            "messages": [
                {"direction": "in", "msg_id": "m-in-2", "kind": "text", "text": "มาขอลิงก์สมัคร Exness ครับ", "time": "16.30 น."},
            ],
        },
    }

    res = care_runner.run_hourly_batch(
        db_path=bl_db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": []},
        fetch_oa_fn=lambda **k: {"ok": True, "threads": oa_threads},
        read_oa_fn=lambda name: oa_chats[name],
        drain_fn=lambda **k: drains.append(k) or {"ok": True},
    )
    assert res["status"] == "processed"
    assert [t["display_name"] for t in res["threads"]] == ["Trader Exness Link"]
    assert res["threads"][0]["action"] == "reply"
    assert res["threads"][0]["standby_until"] is not None
    assert drains[-1]["live"] is True
    assert escalations == []

    with sqlite3.connect(bl_db) as conn:
        row = conn.execute("SELECT channel_basic_id, state, payload_json FROM care_outbox").fetchone()
        assert row[0] == "@484hmkqs"
        assert row[1] == "queued"
        sent_texts = "\n".join(m["text"] for m in json.loads(row[2]))
        assert "https://one.exnessonelink.com/a/111155019/?campaign=45776" in sent_texts
        assert "mooniex" not in sent_texts.lower()
        assert "น้องมูน" not in sent_texts

    shot_file = tmp_path / "shot.png"
    shot_file.write_bytes(b"\x89PNG\r\n\x1a\n")
    oa_threads_mt5 = [
        {"name": "Trader Verify", "unread": 1, "time": "16.35 น.", "preview": "เปิดพอร์ตเสร็จแล้วครับ 195443210"},
    ]
    oa_chats["Trader Verify"] = {
        "ok": True,
        "chat": "Trader Verify",
        "chat_id": "U33333333333333333333333333333333",
        "text": "เปิดพอร์ตเสร็จแล้วครับ 195443210",
        "last_direction": "in",
        "last_message_id": "m-in-3",
        "messages": [
            {"direction": "in", "msg_id": "m-in-3", "kind": "text", "text": "เปิดพอร์ตเสร็จแล้วครับ 195443210", "time": "16.35 น."},
        ],
    }
    res_esc = care_runner.run_hourly_batch(
        db_path=bl_db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        coo_box="mac:project_head-164a50c1",
        fetch_ready_fn=lambda **k: {"ok": True, "rows": []},
        fetch_oa_fn=lambda **k: {"ok": True, "threads": oa_threads_mt5},
        read_oa_fn=lambda name: oa_chats[name],
        drain_fn=lambda **k: {"ok": True},
        screenshot_fn=lambda dname, **k: str(shot_file),
    )
    assert res_esc["threads"][0]["action"] == "escalate"
    assert len(escalations) == 1
    assert escalations[0]["account_slug"] == "black_liquidity"
    assert escalations[0]["screenshot_path"] == str(shot_file)
    assert "195443210" in escalations[0]["reason"]


def test_care_two_gear_20m_standby_zero_token_idle_and_fast_reply(tmp_path: Path, monkeypatch):
    """Rule 3 (Care): Gear-2 20-minute `standby_until` polls every 25s with 0 tokens while idle,
    immediately answers when customer replies within 20 minutes, and extends `standby_until`."""
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda *a, **k: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda *a, **k: None)
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **k: True)

    bl_db = tmp_path / "bl_2gear.db"
    conn0, outbox0, _ = care_outbox.open_runtime(bl_db, account_slug="black_liquidity")
    manual_reenable_sender(outbox0, operator_id="offline-test")
    conn0.close()

    cur_clock = [datetime(2026, 12, 18, 9, 0, 0, tzinfo=timezone.utc)]
    read_calls: list[str] = []

    sidebar_state = {
        "name": "Active Trader",
        "unread": 1,
        "time": "16.00 น.",
        "preview": "มาขอลิงก์ครับ",
    }
    chat_state = {
        "ok": True,
        "chat": "Active Trader",
        "chat_id": "U44444444444444444444444444444444",
        "text": "มาขอลิงก์ครับ",
        "last_direction": "in",
        "last_message_id": "msg-1",
        "messages": [
            {"direction": "in", "msg_id": "msg-1", "kind": "text", "text": "มาขอลิงก์ครับ", "time": "16.00 น."},
        ],
    }

    tick_counter = [0]

    def fake_sleep(sec: float):
        tick_counter[0] += 1
        cur_clock[0] = cur_clock[0] + timedelta(seconds=sec)
        if tick_counter[0] == 1:
            sidebar_state["unread"] = 0
            sidebar_state["preview"] = "สวัสดีครับ รับลิงก์สมัครของโบรกไหนดีครับ Exness หรือ XM พิมพ์บอกผมได้เลยครับ"
        elif tick_counter[0] == 2:
            sidebar_state["unread"] = 0
            sidebar_state["preview"] = "XM ครับ"
            chat_state["last_message_id"] = "msg-2"
            chat_state["messages"] = [
                {"direction": "in", "msg_id": "msg-1", "kind": "text", "text": "มาขอลิงก์ครับ", "time": "16.00 น."},
                {
                    "direction": "out",
                    "msg_id": "msg-out-1",
                    "kind": "text",
                    "text": "สวัสดีครับ รับลิงก์สมัครของโบรกไหนดีครับ Exness หรือ XM พิมพ์บอกผมได้เลยครับ",
                    "time": "16.00 น.",
                },
                {"direction": "in", "msg_id": "msg-2", "kind": "text", "text": "XM ครับ", "time": "16.01 น."},
            ]

    res = care_runner.run_two_gear_care(
        db_path=bl_db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        standby_seconds=1200,
        standby_interval_s=25.0,
        max_standby_ticks=2,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": []},
        fetch_oa_fn=lambda **k: {"ok": True, "threads": [dict(sidebar_state)]},
        read_oa_fn=lambda name: read_calls.append(name) or dict(chat_state),
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: cur_clock[0],
        sleep_fn=fake_sleep,
    )
    assert res["gear2_ticks"] == 2
    assert res["gear2_rounds_processed"] == 1
    assert res["active_standby_remaining"] == 1
    assert len(read_calls) == 2

    with sqlite3.connect(bl_db) as conn:
        payloads = [row[0] for row in conn.execute("SELECT payload_json FROM care_outbox ORDER BY id").fetchall()]
        assert len(payloads) == 2
        second_turn_text = "\n".join(m["text"] for m in json.loads(payloads[1]))
        assert get_channel_profile("black_liquidity").partner_config["xm_link"] in second_turn_text
        assert "\n898DY" in second_turn_text


def test_bl_dm_two_gear_20m_standby_holdtime(tmp_path: Path):
    """Rule 3 (`tools/bl_dm`): live reply stamps `standby_until = now + 20m`; Gear-2 loop answers
    customer follow-up within 20 minutes and skips idle ticks with 0 thread opens."""
    state_dir = tmp_path / "bl_dm_state"
    config = load_config()
    cur_clock = [datetime(2026, 12, 18, 8, 0, 0, tzinfo=timezone.utc)]

    class FakeBlDmBrowser:
        dry_run = False

        def __init__(self, rows_ref: list[dict[str, Any]], threads_ref: dict[str, ThreadState], opens_ref: list[str], sent_ref: list[tuple[str, list[str]]]):
            self._rows = rows_ref
            self._threads = threads_ref
            self._opens = opens_ref
            self._sent = sent_ref

        def read_inbox(self, limit: int = 10, *, include_requests: bool = True) -> list[dict[str, Any]]:
            return [dict(r) for r in self._rows[:limit]]

        def read_conversation(self, conv_id: str, *, allow_unread: bool = False, folder: str = "auto") -> ThreadState:
            self._opens.append(conv_id)
            return self._threads[conv_id]

        def reply_conversation(self, conv_id: str, parts: list[str], *, folder: str = "auto") -> dict[str, Any]:
            self._sent.append((conv_id, list(parts)))
            return {"conv_id": conv_id, "handle": "trader_one", "parts": parts, "sent_parts": len(parts), "status": "sent"}

        def close(self) -> None:
            pass

    inbox_rows = [
        {"conv_id": "conv-101", "handle": "trader_one", "folder": "inbox", "unread": True, "preview_text": "สนใจรับรีเบต Exness ครับ"},
    ]
    threads = {
        "conv-101": ThreadState(
            handle="trader_one",
            conv_id="conv-101",
            folder="inbox",
            exists=True,
            messages=[DmMessage(direction="in", text="สนใจรับรีเบต Exness ครับ", kind="text")],
        )
    }
    opens: list[str] = []
    sent: list[tuple[str, list[str]]] = []

    with DMLedger(state_dir) as ledger:
        b1 = FakeBlDmBrowser(inbox_rows, threads, opens, sent)
        g1 = run_defense(
            [],
            ledger=ledger,
            config=config,
            browser=b1,  # type: ignore[arg-type]
            private_vars={},
            live=True,
            conv_targets=inbox_rows,
            engine="lunar",
            standby_seconds=1200,
        )
        assert g1["handled"][0]["action"] == "replied"
        assert g1["handled"][0]["standby_until"] != ""
        assert len(ledger.list_active_standby(now=cur_clock[0])) == 1
        last_out_line = sent[-1][1][-1].splitlines()[-1]

        tick_idx = [0]

        def fake_dm_sleep(sec: float):
            tick_idx[0] += 1
            cur_clock[0] = cur_clock[0] + timedelta(seconds=sec)
            if tick_idx[0] == 1:
                inbox_rows[0] = {
                    "conv_id": "conv-101",
                    "handle": "trader_one",
                    "folder": "inbox",
                    "unread": False,
                    "preview_text": last_out_line,
                }
            elif tick_idx[0] == 2:
                inbox_rows[0] = {
                    "conv_id": "conv-101",
                    "handle": "trader_one",
                    "folder": "inbox",
                    "unread": False,
                    "preview_text": "ยังไม่เคยครับ",
                }
                threads["conv-101"] = ThreadState(
                    handle="trader_one",
                    conv_id="conv-101",
                    folder="inbox",
                    exists=True,
                    messages=[
                        DmMessage(direction="in", text="สนใจรับรีเบต Exness ครับ", kind="text"),
                        DmMessage(direction="out", text="\n".join(sent[0][1]), kind="text"),
                        DmMessage(direction="in", text="ยังไม่เคยครับ", kind="text"),
                    ],
                )

        g2 = run_two_gear_defense_loop(
            ledger=ledger,
            config=config,
            browser_factory=lambda: FakeBlDmBrowser(inbox_rows, threads, opens, sent),  # type: ignore[return-value]
            private_vars={},
            live=True,
            limit=5,
            engine="lunar",
            gear2_seconds=1200,
            gear2_interval_s=25.0,
            max_gear2_ticks=2,
            clock_fn=lambda: cur_clock[0],
            sleep_fn=fake_dm_sleep,
        )
        assert g2["gear2_ticks"] == 2
        assert g2["gear2_replied_count"] == 1
        assert len(sent) == 2
        assert opens == ["conv-101", "conv-101"]


def test_care_private_hold_re_and_new_friend_zero_history_never_skips(tmp_path: Path) -> None:
    from lib.care.browser_sender import BrowserSender, BrowserSenderConfig, FixtureBrowserDriver, SENDER_ENABLED_FLAG
    from lib.care.outbox import Outbox, make_idempotency_key
    from tools.bl_line_oa.engine import plan_bl_line_oa_turn
    from tools.care_runner import _hold_reason, invoke_care_llm_turn
    import sqlite3

    # 1. Safe triage & holding acks on escalate are NOT dropped
    assert _hold_reason("reply", ["ขอทราบเลข MT4/MT5 ที่เทรดแล้วรีเบตไม่เข้าได้ไหมครับ"]) is None
    assert _hold_reason("escalate", ["ได้รับเลขบัญชีแล้วครับ เดี๋ยวแอดมินตรวจสอบแผนรีเบตให้นะครับ"]) is None
    assert _hold_reason("escalate", ["ได้รับ QR code เรียบร้อยครับ เดี๋ยวแอดมินตรวจสอบให้นะครับ"]) is None

    # Concrete money amounts, %, payout promises, and asking for QR ARE held
    assert _hold_reason("reply", ["โอนเงินคืนให้ 500 บาทครับ"]) is not None
    assert _hold_reason("reply", ["ได้รีเบต $12 ต่อล็อตครับ"]) is not None
    assert _hold_reason("escalate", ["คืนให้ 80% ครับ"]) is not None
    assert _hold_reason("reply", ["รบกวนขอ QR บัญชีธนาคารครับ"]) is not None

    # 2. Brand-new friend (0 outbound admin history) sending "ครับ" or sticker NEVER skips
    bl_new_ack = plan_bl_line_oa_turn([{"direction": "in", "text": "ครับ", "kind": "text"}])
    assert bl_new_ack.action == "reply"
    assert "โบรก" in bl_new_ack.bubbles[0]

    bl_new_sticker = plan_bl_line_oa_turn([{"direction": "in", "text": "", "kind": "sticker"}])
    assert bl_new_sticker.action == "reply"

    # Existing thread WITH prior outbound admin reply still skips bare "ครับ" closure
    bl_existing_ack = plan_bl_line_oa_turn(
        [
            {"direction": "out", "text": "ส่งลิงก์ให้เรียบร้อยครับ", "kind": "text"},
            {"direction": "in", "text": "ครับ", "kind": "text"},
        ]
    )
    assert bl_existing_ack.action == "skip"

    # LLM fallback on @mooniex also overrides skip when 0 outbound history
    def fake_llm_skip(_url: str, _hdrs: Any, _payload: dict[str, Any], _timeout: float) -> dict[str, Any]:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {"action": "skip", "confidence": 0.95, "bubbles": [], "reason": "bare_ack"},
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ]
        }

    mn_new_dec = invoke_care_llm_turn(
        customer_id="Unewfriend",
        display_name="Wadem",
        history_data={"messages": []},
        events_data=[{"text": "ครับ", "type": "text"}],
        media_dir=tmp_path,
        media_files=[],
        account_slug="mooniex",
        env={"GEMINI_API_KEY": "test-key"},
        http_post_fn=fake_llm_skip,
    )
    assert mn_new_dec["action"] == "reply"
    assert len(mn_new_dec["bubbles"]) == 1

    # 3. Winbox logged_out keeps row in `deferred` (`outbox.pending()`) and does NOT disable `care_sender_enabled`
    conn = sqlite3.connect(tmp_path / "winbox_logout.db")
    ob = Outbox(conn)
    ob.init_schema()
    ob.set_flag(SENDER_ENABLED_FLAG, "true")
    rid, _ = ob.enqueue(
        idempotency_key=make_idempotency_key("@587kfqpt", "U1", "Pat_Ni", "t1"),
        recipient_id="U1",
        recipient_display_name="Pat_Ni",
        message_kind="care_reply",
        payload=[{"type": "text", "text": "สวัสดีครับ"}],
        reply_token=None,
        channel_basic_id="@587kfqpt",
    )
    drv = FixtureBrowserDriver("<html><body>LINE Business ID Login</body></html>", url="https://account.line.biz/login")
    bs = BrowserSender(ob, drv, cfg=BrowserSenderConfig(enabled=True), winbox_only=True)
    out_code = bs.process(rid)
    assert out_code == "deferred_logged_out"
    assert ob.get(rid)["state"] == "deferred"
    assert rid in ob.pending()
    assert ob.get_flag(SENDER_ENABLED_FLAG) == "true"
    conn.close()

    # 4. Regression test: `drain_outbox_winbox` passes `profile.channel_account_name` without AttributeError
    captured_driver_kwargs: list[dict[str, Any]] = []

    class _FakeWinboxDriverCtx:
        def __init__(self, **kw: Any) -> None:
            captured_driver_kwargs.append(kw)
            self._drv = FixtureBrowserDriver(
                '<div data-oa-header="true" data-display-name="BLACK LIQUIDITY" data-basic-id="@484hmkqs" data-account-name="@black_liquidity"></div>'
                '<div data-chat-header="true" data-recipient-id="U2" data-recipient-display-name="PM-T"></div>'
                '<textarea class="chat-composer-input"></textarea><button class="chat-send-btn">Send</button>',
                url="https://chat.line.biz/U99c5594629de944663aedf8a57396c14",
            )

        def __enter__(self) -> FixtureBrowserDriver:
            return self._drv

        def __exit__(self, *_a: Any) -> None:
            return None

    bl_drain_db = tmp_path / "bl_drain_test.db"
    c_bl, ob_bl, _ = care_outbox.open_runtime(bl_drain_db, account_slug="black_liquidity")
    ob_bl.set_flag(SENDER_ENABLED_FLAG, "true")
    ob_bl.enqueue(
        idempotency_key=make_idempotency_key("@484hmkqs", "U2", "PM-T", "t2"),
        recipient_id="U2",
        recipient_display_name="PM-T",
        message_kind="care_reply",
        payload=[{"type": "text", "text": "สวัสดีครับ เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ"}],
        reply_token=None,
        channel_basic_id="@484hmkqs",
    )
    c_bl.close()

    orig_drv = care_outbox.WinboxPlaywrightDriver
    care_outbox.WinboxPlaywrightDriver = _FakeWinboxDriverCtx  # type: ignore[assignment]
    try:
        dres = care_outbox.drain_outbox_winbox(db_path=bl_drain_db, live=False, account_slug="black_liquidity")
    finally:
        care_outbox.WinboxPlaywrightDriver = orig_drv
    assert dres["ok"] is True
    assert captured_driver_kwargs[0]["channel_account_name"] == "@black_liquidity"


def test_care_quiet_typing_settle_75s_batches_multi_bubble_burst(tmp_path: Path, monkeypatch) -> None:
    """CEO UX Rule (ก): messages arriving < 75s ago wait for typing settle and batch into 1 reply."""
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda *a, **k: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda *a, **k: None)

    db = tmp_path / "settle_care.db"
    t0 = datetime(2026, 12, 18, 19, 0, 0, tzinfo=timezone.utc)
    queue_rows = [
        {"id": 101, "sender_id": "Uburst", "display_name": "SynthBurst", "status": "ready", "message_type": "text", "payload": {"text": "พอร์ต 990011223 ครับ"}, "created_at": t0.isoformat()},
        {"id": 102, "sender_id": "Uburst", "display_name": "SynthBurst", "status": "ready", "message_type": "text", "payload": {"text": "กับอีกพอร์ต 990011224"}, "created_at": (t0 + timedelta(seconds=20)).isoformat()},
        {"id": 103, "sender_id": "Uburst", "display_name": "SynthBurst", "status": "ready", "message_type": "text", "payload": {"text": "ช่วยเช็กย้อนหลังด้วยครับ"}, "created_at": (t0 + timedelta(seconds=45)).isoformat()},
    ]
    turn_calls: list[dict[str, Any]] = []
    marked_done: list[int] = []

    # At t0 + 60s (15s after newest bubble < 75s): debounced, 0 LLM calls, 0 OA fallback bypass
    res_early = care_runner.run_hourly_batch(
        db_path=db,
        account_slug="mooniex",
        live_send=False,
        force_outside_hours=True,
        typing_settle_seconds=75.0,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": list(queue_rows)},
        fetch_oa_fn=lambda **k: (_ for _ in ()).throw(AssertionError("must not fall back to OA while queue debounced")),
        turn_fn=lambda **kw: turn_calls.append(kw) or {"action": "escalate", "bubbles": ["ได้รับเลขบัญชีแล้วครับ เดี๋ยวแอดมินตรวจสอบให้นะครับ"], "reason": "verify"},
        mark_done_fn=lambda ids: marked_done.extend(ids),
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: t0 + timedelta(seconds=60),
    )
    assert res_early["status"] == "debounced_typing_settle"
    assert res_early["debounced_customers"] == 1
    assert turn_calls == []
    assert marked_done == []

    # At t0 + 130s (85s after newest bubble >= 75s): settled -> all 3 rows batched in 1 turn!
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **k: True)
    res_settled = care_runner.run_hourly_batch(
        db_path=db,
        account_slug="mooniex",
        live_send=False,
        force_outside_hours=True,
        typing_settle_seconds=75.0,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": list(queue_rows)},
        turn_fn=lambda **kw: turn_calls.append(kw) or {"action": "escalate", "bubbles": ["ได้รับเลขบัญชีแล้วครับ เดี๋ยวแอดมินตรวจสอบให้นะครับ"], "reason": "verify"},
        mark_done_fn=lambda ids: marked_done.extend(ids),
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: t0 + timedelta(seconds=130),
    )
    assert res_settled["status"] == "processed"
    assert len(turn_calls) == 1
    assert len(turn_calls[0]["events_data"]) == 3
    assert marked_done == [101, 102, 103]


def test_care_one_holding_ack_and_near_duplicate_outbound_silence(tmp_path: Path, monkeypatch) -> None:
    """CEO UX Rules (ข) & (ค): never send a 2nd/3rd holding ack or near-duplicate reply while an escalation is open."""
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda *a, **k: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda *a, **k: None)

    # Direct check on the 3 holding variants reported by CEO
    first_ack = ["ได้รับเลขบัญชีแล้วครับ เดี๋ยวแอดมินตรวจสอบให้นะครับ"]
    assert care_runner._is_near_duplicate_outbound(["ได้รับเลขบัญชีแล้วครับ เดี๋ยวแอดมินตรวจสอบแผนรีเบตให้นะครับ"], first_ack)[0] is True
    assert care_runner._is_near_duplicate_outbound(["ได้รับข้อมูลเพิ่มเติมแล้วครับ เดี๋ยวแอดมินตรวจสอบย้อนหลังให้พร้อมกันเลยนะครับ"], first_ack)[0] is True
    assert care_runner._is_near_duplicate_outbound(["ตรวจสอบเรียบร้อยครับ พอร์ตผูกภายใต้กลุ่มพาร์ทเนอร์แล้วครับ"], first_ack)[0] is False

    db = tmp_path / "single_hold_care.db"
    t0 = datetime(2026, 12, 18, 19, 0, 0, tzinfo=timezone.utc)
    letters: list[dict[str, Any]] = []
    turn_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **kw: letters.append(kw) or True)

    # Turn 1: initial account check -> sends 1 holding ack + 1 escalation letter
    r1 = [{"id": 201, "sender_id": "Usynth_hold", "display_name": "SynthTrader", "status": "ready", "message_type": "text", "payload": {"text": "เช็กพอร์ต 990011223 ครับ"}, "created_at": (t0 - timedelta(seconds=90)).isoformat()}]
    res1 = care_runner.run_hourly_batch(
        db_path=db,
        account_slug="mooniex",
        live_send=False,
        force_outside_hours=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": r1},
        turn_fn=lambda **kw: turn_calls.append(kw) or {"action": "escalate", "bubbles": first_ack, "reason": "check_exness"},
        mark_done_fn=lambda ids: None,
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: t0,
    )
    assert res1["threads"][0]["outbox_id"] is not None
    assert len(turn_calls) == 1
    assert len(letters) == 1

    # Turn 2 (3 minutes later): customer types follow-up "ยังไงแจ้งผมหน่อยนะครับ" -> 0 LLM calls, 0 new outbox bubbles, silent COO update!
    r2 = [{"id": 202, "sender_id": "Usynth_hold", "display_name": "SynthTrader", "status": "ready", "message_type": "text", "payload": {"text": "ยังไงแจ้งผมหน่อยนะครับ"}, "created_at": (t0 + timedelta(seconds=90)).isoformat()}]
    res2 = care_runner.run_hourly_batch(
        db_path=db,
        account_slug="mooniex",
        live_send=False,
        force_outside_hours=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": r2},
        turn_fn=lambda **kw: turn_calls.append(kw) or {"action": "escalate", "bubbles": ["ได้รับข้อมูลเพิ่มเติมแล้วครับ เดี๋ยวแอดมินตรวจสอบย้อนหลังให้พร้อมกันเลยนะครับ"], "reason": "dup"},
        mark_done_fn=lambda ids: None,
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: t0 + timedelta(seconds=180),
    )
    assert res2["threads"][0]["outbox_id"] is None
    assert len(turn_calls) == 1  # ZERO extra LLM calls!
    assert len(letters) == 2 and "followup_while_holding" in letters[-1]["reason"]

    with sqlite3.connect(db) as conn:
        out_count = conn.execute("SELECT COUNT(*) FROM care_outbox WHERE recipient_id='Usynth_hold'").fetchone()[0]
    assert out_count == 1


def test_bl_dm_typing_settle_and_open_escalation_holding_silence(tmp_path: Path, monkeypatch) -> None:
    """CEO UX Rules (ก)-(ค) on `tools/bl_dm`: 75s preview settle + silence while `needs_human == 1`."""
    from tools.bl_dm.cli import filter_settled_inbox_rows
    # An escalation here would otherwise write a real letter and type into a live pane.
    monkeypatch.setattr("tools.bl_dm.cli.deliver_coo_escalation_alert", lambda *a, **k: {"delivered": True})

    state_dir = tmp_path / "bl_dm_ux"
    config = load_config()
    t0 = datetime(2026, 12, 18, 19, 0, 0, tzinfo=timezone.utc)

    with DMLedger(state_dir) as ledger:
        row_b1 = [{"conv_id": "c-77", "handle": "burst_trader", "folder": "inbox", "unread": True, "preview_text": "สวัสดีครับ"}]
        settled_0, deb_0 = filter_settled_inbox_rows(row_b1, ledger, settle_seconds=75.0, now=t0)
        assert settled_0 == [] and deb_0 == 1

        # Customer types a 2nd bubble 20s later -> resets 75s timer!
        row_b2 = [{"conv_id": "c-77", "handle": "burst_trader", "folder": "inbox", "unread": True, "preview_text": "สนใจย้ายพาร์ทเนอร์ Exness ครับ"}]
        settled_20, deb_20 = filter_settled_inbox_rows(row_b2, ledger, settle_seconds=75.0, now=t0 + timedelta(seconds=20))
        assert settled_20 == [] and deb_20 == 1

        # At t0 + 80s (only 60s since 2nd bubble < 75s): still waiting!
        settled_80, deb_80 = filter_settled_inbox_rows(row_b2, ledger, settle_seconds=75.0, now=t0 + timedelta(seconds=80))
        assert settled_80 == [] and deb_80 == 1

        # At t0 + 100s (80s since 2nd bubble >= 75s): settled & released!
        settled_100, deb_100 = filter_settled_inbox_rows(row_b2, ledger, settle_seconds=75.0, now=t0 + timedelta(seconds=100))
        assert len(settled_100) == 1 and deb_100 == 0

        # Open escalation silence: once escalated (`needs_human=1`), customer follow-up sends 0 auto bubbles
        sent_parts: list[list[str]] = []

        class _StubDmBrowser:
            dry_run = False

            def __init__(self, msgs: list[DmMessage]) -> None:
                self._msgs = msgs

            def read_conversation(self, cid: str, *, allow_unread: bool = False, folder: str = "auto") -> ThreadState:
                return ThreadState(handle="esc_trader", conv_id=cid, folder=folder, exists=True, messages=self._msgs)

            def reply_conversation(self, cid: str, parts: list[str], *, folder: str = "auto") -> dict[str, Any]:
                sent_parts.append(list(parts))
                return {"conv_id": cid, "handle": "esc_trader", "parts": parts, "sent_parts": len(parts), "status": "sent"}

        # A message in a script we do not read -> escalates (`needs_human=1`, 0 bubbles sent). An
        # unreadable share no longer does: it gets one opening line (tests/test_bl_dm_parked_retry.py).
        foreign = DmMessage(direction="in", text="请问这个怎么开户", kind="text")
        b_esc1 = _StubDmBrowser([foreign])
        out1 = run_defense(
            [],
            ledger=ledger,
            config=config,
            browser=b_esc1,  # type: ignore[arg-type]
            private_vars={},
            live=True,
            conv_targets=[{"conv_id": "c-88", "handle": "esc_trader", "folder": "inbox", "unread": True, "preview_text": "请问这个怎么开户"}],
            engine="lunar",
        )
        assert out1["handled"][0]["action"] == "needs_human"
        assert sent_parts == []

        # Customer appends "สนใจ XM ครับ" before COO answers -> MUST NOT auto-reply while escalation open!
        b_esc2 = _StubDmBrowser(
            [
                foreign,
                DmMessage(direction="in", text="สนใจ XM ครับ", kind="text"),
            ]
        )
        out2 = run_defense(
            [],
            ledger=ledger,
            config=config,
            browser=b_esc2,  # type: ignore[arg-type]
            private_vars={},
            live=True,
            conv_targets=[{"conv_id": "c-88", "handle": "esc_trader", "folder": "inbox", "unread": True, "preview_text": "สนใจ XM ครับ"}],
            engine="lunar",
        )
        assert out2["handled"][0]["action"] == "needs_human"
        assert "followup_while_open_escalation" in out2["handled"][0]["reason"]
        assert sent_parts == []


def test_oa_old_month_timestamps_and_healthy_auto_queue_skip_oa_scrape(tmp_path: Path, monkeypatch):
    """P0 regression:
    1. Old date/month stamps ('20 ส.ค.', '7 ส.ค.', 'Aug 20', '12/08/2026') are ignored even when unread=1.
    2. When `mooniex` Supabase `auto:care_queue` is healthy and empty with no active standby, OA sidebar is not scraped.
    3. Double-rejected CareGate output (`applied is None`) escalates silently (`bubbles=[]`, `outbox_id is None`)."""
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda *a, **k: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda *a, **k: None)
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **k: True)

    fixed_now = datetime(2026, 12, 18, 20, 30, 0, tzinfo=timezone.utc)

    # 1. Healthy `auto:care_queue` on `mooniex` with 0 active standby -> skips OA scrape completely
    oa_list_calls: list[int] = []
    res_healthy = care_runner.run_hourly_batch(
        db_path=tmp_path / "mooniex_healthy.db",
        account_slug="mooniex",
        live_send=False,
        force_outside_hours=True,
        typing_settle_seconds=0.0,
        fetch_ready_fn=lambda **k: {"ok": True, "source": "auto:care_queue", "rows": []},
        fetch_oa_fn=lambda **k: oa_list_calls.append(1) or {"ok": True, "threads": []},
        read_oa_fn=lambda name: (_ for _ in ()).throw(AssertionError(f"must not open {name}")),
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: fixed_now,
    )
    assert res_healthy["status"] == "idle_zero_tokens"
    assert oa_list_calls == []

    # 2. Historical month/date stamps on OA threads MUST be ignored even if `unread=1`
    stale_threads = [
        {"name": "SynthOldAugOne", "unread": 1, "time": "20 ส.ค.", "preview": "เก่าแล้ว"},
        {"name": "SynthOldAugTwo", "unread": 1, "time": "7 ส.ค.", "preview": "เก่าแล้ว"},
        {"name": "SynthOldNov", "unread": 2, "time": "15 พ.ย.", "preview": "เดือนก่อน"},
        {"name": "SynthOldEng", "unread": 1, "time": "Aug 20", "preview": "old thread"},
    ]
    opened_threads: list[str] = []
    res_stale = care_runner.run_hourly_batch(
        db_path=tmp_path / "bl_stale.db",
        account_slug="black_liquidity",
        live_send=False,
        force_outside_hours=True,
        typing_settle_seconds=0.0,
        fetch_ready_fn=lambda **k: {"ok": False, "error": "no_webhook", "rows": []},
        fetch_oa_fn=lambda **k: {"ok": True, "threads": stale_threads},
        read_oa_fn=lambda name: opened_threads.append(name) or {"ok": True, "text": "stale"},
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: fixed_now,
    )
    assert res_stale["status"] == "idle_zero_tokens"
    assert opened_threads == []

    # Gear-2 wake precheck also ignores stale timestamps
    has_sig, sig_why = care_runner._has_gear2_wake_signal(
        profile=get_channel_profile("black_liquidity"),
        active_standby=[],
        fetch_ready_fn=lambda **k: {"ok": True, "rows": []},
        fetch_oa_fn=lambda **k: {"ok": True, "threads": stale_threads},
        now_th=fixed_now.astimezone(care_runner.TH),
    )
    assert has_sig is False and sig_why == "idle_zero_tokens"

    # 3. Double-rejected CareGate output (`applied is None`) escalates silently (`outbox_id is None`, 0 customer bubbles)
    esc_db = tmp_path / "silent_fallback.db"
    res_fb = care_runner.run_hourly_batch(
        db_path=esc_db,
        account_slug="mooniex",
        live_send=False,
        force_outside_hours=True,
        typing_settle_seconds=0.0,
        fetch_ready_fn=lambda **k: {
            "ok": True,
            "source": "auto:care_queue",
            "rows": [
                {
                    "id": 501,
                    "sender_id": "U99999999999999999999999999999999",
                    "status": "ready",
                    "message_type": "text",
                    "created_at": "2026-12-18T20:20:00Z",
                    "payload": {"text": "ทดสอบ"},
                }
            ],
        },
        turn_fn=lambda **k: {"action": "reply", "bubbles": []},  # invalid empty reply -> CareGate rejects twice
        mark_done_fn=lambda ids: None,
        drain_fn=lambda **k: {"ok": True},
        clock_fn=lambda: fixed_now,
    )
    assert res_fb["status"] == "processed"
    assert res_fb["threads"][0]["action"] == "escalate"
    assert res_fb["threads"][0]["outbox_id"] is None
    with sqlite3.connect(esc_db) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM care_outbox").fetchone()[0]
        assert cnt == 0


