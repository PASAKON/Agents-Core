"""Offline unit tests for BLACK LIQUIDITY LINE OA (@484hmkqs) 2-Gear LuNar Responder.

Zero network calls, zero live browser connections, zero real customer PII.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from tools.bl_line_oa import (
    BL_BOT_ID,
    BL_DISPLAY_NAME,
    BL_OA_CHAT_URL,
    MOONIEX_BOT_ID,
)
from tools.bl_line_oa.browser import (
    BlLineOaBrowser,
    LineOaHazardError,
    LineOaLiveGateBlocked,
    LineOaRefused,
    LineOaThreadState,
    is_protected_other_oa_url,
    select_or_create_bl_tab,
)
from tools.bl_line_oa.cli import (
    main,
    run_two_gear_responder,
    should_inspect_sidebar_row,
    single_instance_runner_lock,
)
from tools.bl_line_oa.engine import (
    DEFAULT_BL_EXNESS_PARTNER_ID,
    DEFAULT_BL_EXNESS_PARTNER_URL,
    DEFAULT_BL_EXNESS_SIGNUP_URL,
    DEFAULT_BL_XM_CODE,
    DEFAULT_BL_XM_EXISTING_VIDEO_URL,
    DEFAULT_BL_XM_SIGNUP_URL,
    LineOaMessage,
    plan_bl_line_oa_turn,
    validate_bl_line_oa_bubbles,
)
from tools.bl_line_oa.ledger import BlLineOaLedger


def _assert_clean_bl_bubbles(bubbles: tuple[str, ...] | list[str]) -> None:
    violations = validate_bl_line_oa_bubbles(bubbles)
    assert violations == [], f"BL LINE OA bubbles failed validation ({violations}): {bubbles!r}"


def test_brand_isolation_hard_blocks_mooniex_mypasakon_and_money_amounts() -> None:
    for leaked in (
        "ทักแอดมิน @mooniex ได้เลยครับ",
        "ทีมงาน MoonieX ยินดีดูแลครับ",
        "แอดไลน์ @587kfqpt ได้เลยครับ",
        "เดี๋ยวน้องมูนเช็กให้ครับ",
        "กรอกรหัส MNVIP30 ได้เลยครับ",
        "กรอกรหัส MNFUNDS ได้เลยครับ",
        "กรอกรหัส QPHQ7 ได้เลยครับ",
        "สมัครผ่าน https://clicks.pipaffiliates.com/c?c=1371559&l=th&p=1",
        "สมัครผ่าน https://one.exnessonelink.com/a/111153708/?campaign=45775",
        "ช่อง MYPASAKON ครับ",
        "เดี๋ยวคุณกอล์ฟดูให้ครับ",
    ):
        assert "forbidden_brand_leak" in validate_bl_line_oa_bubbles([leaked]), leaked

    assert "forbidden_rebate_pct" in validate_bl_line_oa_bubbles(["คืนรีเบต 80% ทุกไม้ครับ"])
    assert "forbidden_money_amount" in validate_bl_line_oa_bubbles(["ได้คืน 12 ดอลลาร์ต่อล็อตครับ"])
    assert "contains_emoji" in validate_bl_line_oa_bubbles(["สวัสดีครับ 😊"])
    assert validate_bl_line_oa_bubbles(["1", "2", "3", "4"]) == []
    assert "too_many_bubbles:5" in validate_bl_line_oa_bubbles(["1", "2", "3", "4", "5"])

    # Official BLACK LIQUIDITY links + standalone 898DY pass cleanly
    _assert_clean_bl_bubbles(
        [
            "ส่งลิงก์สมัคร Exness สำหรับรับรีเบตของช่องให้ด้านล่างนี้เลยครับ",
            DEFAULT_BL_EXNESS_SIGNUP_URL,
            "เปิดพอร์ตจริง MT5 Standard เสร็จแล้วส่งเลข MT5 มาให้ผมเช็กสิทธิ์ได้เลยครับ",
        ]
    )
    _assert_clean_bl_bubbles(
        [
            DEFAULT_BL_XM_EXISTING_VIDEO_URL,
            "ทำตามคลิปนี้ได้เลยครับ เปิดเสร็จส่งเลข MT5 มาให้ผมเช็กครับ",
            DEFAULT_BL_XM_CODE,
        ]
    )


def test_tiktok_link_handoff_and_full_clickable_affiliate_closing_flows() -> None:
    # 1. Customer arrives from TikTok @484hmkqs buffer saying "มาขอลิ้งค์ครับ" (broker not named yet)
    h1 = [{"direction": "in", "text": "มาขอลิ้งค์ครับ"}]
    d1 = plan_bl_line_oa_turn(h1)
    assert d1.action == "reply"
    assert d1.stage == "line_handoff_ask_broker"
    assert len(d1.bubbles) == 1
    _assert_clean_bl_bubbles(d1.bubbles)

    # Customer answers "Exness ครับ" -> receives clickable BL Exness campaign=45776 link + steps (3 bubbles)
    h2 = h1 + [
        {"direction": "out", "text": d1.bubbles[0]},
        {"direction": "in", "text": "Exness ครับ"},
    ]
    d2 = plan_bl_line_oa_turn(h2)
    assert d2.action == "reply"
    assert d2.stage == "line_handoff_exness_signup_link"
    assert len(d2.bubbles) == 3
    assert d2.bubbles[1] == DEFAULT_BL_EXNESS_SIGNUP_URL
    _assert_clean_bl_bubbles(d2.bubbles)

    # 2. Direct XM link request -> clickable BL XM c=1371560 link + standalone 898DY bubble
    d_xm = plan_bl_line_oa_turn([{"direction": "in", "text": "ขอลิงก์สมัคร XM หน่อยครับ"}])
    assert d_xm.action == "reply"
    assert d_xm.stage == "line_handoff_xm_signup_link"
    assert d_xm.bubbles[1] == DEFAULT_BL_XM_SIGNUP_URL
    assert d_xm.bubbles[2] == "898DY"
    _assert_clean_bl_bubbles(d_xm.bubbles)

    # 3. Exness migration link request -> the channel's short link alone (CEO Q-20261224-1534-3378)
    d_mig = plan_bl_line_oa_turn([{"direction": "in", "text": "ขอลิงก์ย้ายพาร์ทเนอร์ Exness ครับ"}])
    assert d_mig.action == "reply"
    assert d_mig.stage == "line_handoff_exness_migrate_link"
    assert d_mig.bubbles[1] == DEFAULT_BL_EXNESS_PARTNER_URL
    assert len(d_mig.bubbles) == 3
    assert not any(DEFAULT_BL_EXNESS_PARTNER_ID in b for b in d_mig.bubbles)
    _assert_clean_bl_bubbles(d_mig.bubbles)

    # 4. Colloquial 'ย้ายก้ได้ครับ' after 2-option Exness prompt -> Exness migration steps with the short link
    d_colloq = plan_bl_line_oa_turn(
        [
            {"direction": "in", "text": "Exness ครับ"},
            {"direction": "out", "text": "สวัสดีครับ เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ"},
            {"direction": "in", "text": "ไม่ได้หรอครับ"},
            {"direction": "out", "text": "ได้ครับ เดี๋ยวผมช่วยดูให้ครับ ตอนนี้มีบัญชี Exness อยู่แล้ว หรือยังไม่มีบัญชีครับ"},
            {"direction": "in", "text": "มีครับ"},
            {"direction": "out", "text": "ของ Exness ทำรับรีเบตได้ 2 แบบครับ สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"},
            {"direction": "in", "text": "ย้ายก้ได้ครับ"},
        ]
    )
    assert d_colloq.action == "reply"
    assert d_colloq.stage == "stage3a_exness_migrate_steps"
    assert DEFAULT_BL_EXNESS_PARTNER_URL in d_colloq.bubbles
    assert not any(DEFAULT_BL_EXNESS_PARTNER_ID in b for b in d_colloq.bubbles)
    _assert_clean_bl_bubbles(d_colloq.bubbles)

    # 4. Existing XM trader -> @black_liquidity tutorial video + minimal step + standalone 898DY
    d_xm_old = plan_bl_line_oa_turn(
        [{"direction": "in", "text": "มีบัญชี XM อยู่แล้วครับ ไม่เคยได้รีเบตเลย"}]
    )
    assert d_xm_old.action == "reply"
    assert d_xm_old.stage == "stage3b_xm_existing_additional_account"
    assert d_xm_old.bubbles[0] == DEFAULT_BL_XM_EXISTING_VIDEO_URL
    assert d_xm_old.bubbles[2] == "898DY"
    _assert_clean_bl_bubbles(d_xm_old.bubbles)

    # 5. Taught partner-change impact & pre-partner past-trades FAQs
    d_imp = plan_bl_line_oa_turn(
        [
            {"direction": "in", "text": "เทรด Exness อยู่ครับ ไม่เคยได้รีเบต"},
            {"direction": "out", "text": "สะดวกย้ายพาร์ทเนอร์ในโปรไฟล์เดิม หรือเปิดบัญชีใหม่ด้วยอีเมลใหม่ครับ"},
            {"direction": "in", "text": "ย้ายพาร์ทเนอมีผลไรมั้ยครับ"},
        ]
    )
    assert d_imp.stage == "kb_partner_change_impact"
    assert d_imp.facts["exness_route_preference"] is None
    _assert_clean_bl_bubbles(d_imp.bubbles)

    d_past = plan_bl_line_oa_turn(
        [
            {"direction": "in", "text": "แล้วไม้เก่าได้มั้ยครับ"},
            {"direction": "in", "text": "ก่อนหน้านี้"},
        ]
    )
    assert d_past.stage == "kb_past_trades_before_partner"
    _assert_clean_bl_bubbles(d_past.bubbles)


def test_zero_guessing_escalations_for_media_mt5_backpay_and_untaught_questions() -> None:
    # 1. Image attachment
    d_img = plan_bl_line_oa_turn([LineOaMessage(direction="in", kind="image", text="")])
    assert d_img.action == "needs_human"
    assert d_img.stage == "escalate_coo_media"
    assert d_img.reason == "media_attachment:image"

    # 2. MT5 account verification check
    d_mt5 = plan_bl_line_oa_turn(
        [
            {"direction": "in", "text": "สมัคร Exness เสร็จแล้วครับ เลข MT5 87654321"},
        ]
    )
    assert d_mt5.action == "needs_human"
    assert d_mt5.stage == "escalate_coo_account_check"
    assert d_mt5.mt5_id == "87654321"

    # 3. Back-pay / missing rebate inquiry
    d_bp = plan_bl_line_oa_turn(
        [{"direction": "in", "text": "เดือนที่แล้วรีเบตไม่เข้า เช็คย้อนหลังให้หน่อยครับ"}]
    )
    assert d_bp.action == "needs_human"
    assert d_bp.stage == "escalate_coo_backpay"

    # 4. Untaught technical question
    d_un = plan_bl_line_oa_turn(
        [{"direction": "in", "text": "บัญชี Raw Spread กับ Zero ต่างกันยังไงครับ"}]
    )
    assert d_un.action == "needs_human"
    assert d_un.stage == "escalate_coo_unknown_question"


def test_winbox_9285_tab_isolation_never_disturbs_mooniex_tab(tmp_path: Path) -> None:
    class _FakeLoc:
        def __init__(self, text: str = "", count_val: int = 0):
            self._text = text
            self._count = count_val

        def count(self) -> int:
            return self._count

        def inner_text(self, **_kw: Any) -> str:
            return self._text

    class _FakePage:
        def __init__(self, url: str, body_text: str = f"{BL_DISPLAY_NAME}\nแชท"):
            self.url = url
            self.body_text = body_text
            self.closed = False
            self.navigated_to: list[str] = []
            self.viewport: dict[str, int] | None = None

        def set_viewport_size(self, vp: dict[str, int]) -> None:
            self.viewport = vp

        def goto(self, url: str, **_kw: Any) -> None:
            self.url = url
            self.navigated_to.append(url)

        def wait_for_timeout(self, _ms: int) -> None:
            pass

        def close(self) -> None:
            self.closed = True

        def locator(self, sel: str) -> _FakeLoc:
            if sel == "body":
                return _FakeLoc(text=self.body_text, count_val=1)
            return _FakeLoc(count_val=0)

    class _FakeCtx:
        def __init__(self, pages: list[_FakePage]):
            self.pages = pages

        def new_page(self) -> _FakePage:
            pg = _FakePage("about:blank")
            self.pages.append(pg)
            return pg

    mooniex_tab = _FakePage(
        f"https://chat.line.biz/{MOONIEX_BOT_ID}/chat/U11111111111111111111111111111111",
        body_text="MoonieX Officials",
    )
    assert is_protected_other_oa_url(mooniex_tab.url) is True
    assert is_protected_other_oa_url(BL_OA_CHAT_URL) is False

    ctx = _FakeCtx([mooniex_tab])
    bl_tab, created = select_or_create_bl_tab(ctx)
    assert created is True
    assert bl_tab is not mooniex_tab
    assert mooniex_tab.navigated_to == []
    assert mooniex_tab.closed is False
    assert bl_tab.url == BL_OA_CHAT_URL
    assert bl_tab.viewport == {"width": 1400, "height": 900}

    # Re-selecting attaches to the existing BL tab without creating a 3rd tab or touching Tab 0
    bl_tab2, created2 = select_or_create_bl_tab(ctx)
    assert created2 is False
    assert bl_tab2 is bl_tab
    assert len(ctx.pages) == 2

    # Trying to drive a protected @mooniex tab directly raises LineOaHazardError immediately
    drv_bad = BlLineOaBrowser(page=mooniex_tab, state_dir=tmp_path / "state", dry_run=True)
    with pytest.raises(LineOaHazardError, match="forbidden_other_oa_tab"):
        drv_bad.verify_channel_ready()


def test_already_answered_thread_idempotency_two_gear_standby_and_coo_dedupe(
    tmp_path: Path,
) -> None:
    """End-to-end offline simulation of:
    1) Already-answered thread (like COO's manual reply where latest message is `direction='out'`):
       seeded as `already_replied` with ZERO duplicate sends and skipped on future sweeps!
    2) New inbound customer (`'มาขอลิ้งค์ครับ'`) -> Gear 1 sends reply & arms 20-minute Gear 2;
       on Gear-2 tick #1 (18s later), customer replies `'Exness ครับ'` -> answered immediately
       with clickable `campaign=45776` link; on Gear-2 tick #2, customer sends MT5 ID `'55667788'` ->
       escalated ONCE to `project_head-164a50c1` (and deduplicated on Gear-2 tick #3!).
    3) `single_instance_runner_lock` prevents overlapping timer processes while Gear 2 is active."""
    state_dir = tmp_path / "bl_line_oa_state"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261217-1915-89dc\n", encoding="utf-8")

    # Verify single-instance flock blocks a concurrent second runner
    with single_instance_runner_lock(state_dir) as first_lock:
        assert first_lock is True
        with single_instance_runner_lock(state_dir) as second_lock:
            assert second_lock is False

    cur_time = datetime(2026, 12, 18, 9, 30, 0, tzinfo=timezone.utc)  # 16:30 TH (inside 07:00-23:35 TH)

    def _clock() -> datetime:
        return cur_time

    threads_dom: dict[str, dict[str, Any]] = {
        "Synth Already Answered": {
            "chat_id": "Ucba00000000000000000000000000001",
            "unread": 0,
            "messages": [
                LineOaMessage(direction="in", text="มาขอลิ้งค์ครับ", msg_id="1001", time="15.43 น."),
                LineOaMessage(
                    direction="out",
                    text=DEFAULT_BL_EXNESS_SIGNUP_URL,
                    msg_id="1002",
                    time="16.23 น.",
                ),
                LineOaMessage(
                    direction="out",
                    text="2. พอยืนยันตัวตนเสร็จ กดเปิดบัญชีจริง MT5 Standard แล้วส่งเลขบัญชี MT5 มาในแชทนี้ได้เลยครับ",
                    msg_id="1003",
                    time="16.24 น.",
                ),
            ],
        },
        "Synth Active Lead": {
            "chat_id": "Uact00000000000000000000000000002",
            "unread": 1,
            "messages": [
                LineOaMessage(direction="in", text="มาขอลิ้งค์ครับ", msg_id="2001", time="16.30 น."),
            ],
        },
    }

    sent_history: list[tuple[str, list[str]]] = []
    read_calls: list[str] = []
    coo_alerts: list[str] = []

    class _FakeOaDriver:
        dry_run = False

        def __init__(self, keep_warm: bool) -> None:
            self.keep_warm = keep_warm

        def __enter__(self) -> "_FakeOaDriver":
            return self

        def __exit__(self, *exc: Any) -> None:
            pass

        def list_threads(self, limit: int = 15) -> list[dict[str, Any]]:
            out = []
            for idx, (name, info) in enumerate(threads_dom.items()):
                last_txt = info["messages"][-1].text or f"[{info['messages'][-1].kind}]"
                out.append(
                    {
                        "index": idx,
                        "display_name": name,
                        "time": info["messages"][-1].time,
                        "preview": last_txt,
                        "unread": info["unread"],
                        "active": False,
                    }
                )
            return out[:limit]

        def read_thread(self, display_name: str, *, unread_hint: int = 0) -> LineOaThreadState:
            read_calls.append(display_name)
            info = threads_dom[display_name]
            info["unread"] = 0
            return LineOaThreadState(
                display_name=display_name,
                chat_id=info["chat_id"],
                exists=True,
                unread=unread_hint,
                messages=list(info["messages"]),
            )

        def send_bubbles(self, display_name: str, bubbles: list[str]) -> dict[str, Any]:
            clean = list(bubbles)
            sent_history.append((display_name, clean))
            info = threads_dom[display_name]
            for i, b in enumerate(clean, 1):
                info["messages"].append(
                    LineOaMessage(
                        direction="out",
                        text=b,
                        msg_id=f"out-{len(info['messages']) + i}",
                        time="16.30 น.",
                    )
                )
            return {"display_name": display_name, "bubbles": clean, "sent_count": len(clean), "status": "sent"}

    sleep_calls: list[float] = []

    def _on_sleep(sec: float) -> None:
        nonlocal cur_time
        sleep_calls.append(sec)
        cur_time = cur_time + timedelta(seconds=sec)
        # Simulate real-time customer follow-ups arriving during Gear-2 18s sleeps!
        if len(sleep_calls) == 1:
            threads_dom["Synth Active Lead"]["unread"] = 1
            threads_dom["Synth Active Lead"]["messages"].append(
                LineOaMessage(direction="in", text="Exness ครับ", msg_id="2005", time="16.31 น.")
            )
        elif len(sleep_calls) == 2:
            threads_dom["Synth Active Lead"]["unread"] = 1
            threads_dom["Synth Active Lead"]["messages"].append(
                LineOaMessage(direction="in", text="สมัครแล้วครับ เลข MT5 55667788", msg_id="2010", time="16.31 น.")
            )
        # On sleep #3: customer is waiting for COO (no new message, unread=0, preview unchanged,
        # AND we also force a check that even if unread were 1 on the same msg_id, dedupe holds!)
        elif len(sleep_calls) == 3:
            threads_dom["Synth Active Lead"]["unread"] = 1

    def _fake_coo_notify(alert_body: str) -> dict[str, Any]:
        coo_alerts.append(alert_body)
        return {"delivered": True, "recipient": "mac:project_head-164a50c1", "detail": "agentapi:ok"}

    with BlLineOaLedger(state_dir) as ledger:
        summary = run_two_gear_responder(
            ledger=ledger,
            browser_factory=_FakeOaDriver,
            private_vars={},
            live=True,
            gear2_seconds=1200,
            gear2_interval_s=18.0,
            max_gear2_ticks=3,
            coo_recipient="project_head-164a50c1",
            coo_notifier=_fake_coo_notify,
            clock_fn=_clock,
            sleep_fn=_on_sleep,
        )

        # 1. `Synth Already Answered` was read ONCE in Gear 1, recognized as `already_replied`,
        #    NEVER sent any message, and NEVER re-opened in Gear-2 ticks 1..3!
        assert [name for name, _ in sent_history] == ["Synth Active Lead", "Synth Active Lead"]
        assert read_calls.count("Synth Already Answered") == 1
        by_name_g1 = {h["display_name"]: h for h in summary["gear1"]["handled"]}
        assert by_name_g1["Synth Already Answered"]["action"] == "none"
        assert by_name_g1["Synth Already Answered"]["reason"] == "already_replied"

        # 2. `Synth Active Lead` received Turn-1 broker prompt in Gear 1, then clickable Exness link in Gear 2!
        assert sent_history[0][1] == ["สวัสดีครับ รับลิงก์สมัครของโบรกไหนดีครับ Exness หรือ XM พิมพ์บอกผมได้เลยครับ"]
        assert sent_history[1][1][1] == DEFAULT_BL_EXNESS_SIGNUP_URL
        assert summary["gear2_ticks"] == 3
        assert summary["gear2_replied_count"] == 1

        # 3. MT5 ID 55667788 escalated ONCE on Gear-2 tick #2 and was deduplicated on Gear-2 tick #3!
        assert len(coo_alerts) == 1
        assert "Synth Active Lead" in coo_alerts[0]
        assert "55667788" in coo_alerts[0]
        assert len(ledger.list_escalations(mode="live")) == 1

        # 4. Also verify `should_inspect_sidebar_row` skips unchanged preview when unread == 0
        assert (
            should_inspect_sidebar_row(
                {
                    "display_name": "Synth Already Answered",
                    "preview": "2. พอยืนยันตัวตนเสร็จ กดเปิดบัญชีจริง MT5 Standard แล้วส่งเลขบัญชี MT5 มาในแชทนี้ได้เลยครับ",
                    "unread": 0,
                },
                ledger,
            )
            is False
        )


def test_live_gate_and_cli_test_text(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.delenv("BL_LINE_OA_LIVE", raising=False)

    # `--live` without BL_LINE_OA_LIVE=1 + LIVE_APPROVED refuses cleanly with exit code 5
    rc_refused = main(["--state-dir", str(state_dir), "run", "--live"])
    assert rc_refused == 5
    err = json.loads(capsys.readouterr().out)
    assert "live_refused" in err["error"]

    # `send_bubbles` in live mode also enforces check_live_gate directly
    drv = BlLineOaBrowser(page=object(), state_dir=state_dir, dry_run=False, env={})
    with pytest.raises(LineOaLiveGateBlocked):
        drv.send_bubbles("Synth User", ["สวัสดีครับ"])

    # `send_bubbles` refuses `already_replied` when last bubble is `out`
    (state_dir / "LIVE_APPROVED").write_text("Q-20261217-1915-89dc\n", encoding="utf-8")
    drv_ok = BlLineOaBrowser(page=object(), state_dir=state_dir, dry_run=False, env={"BL_LINE_OA_LIVE": "1"})
    drv_ok.read_thread = lambda name, unread_hint=0: LineOaThreadState(  # type: ignore[method-assign]
        display_name=name,
        chat_id="U1234567890abcdef1234567890abcdef",
        exists=True,
        messages=[LineOaMessage(direction="out", text="ตอบไปแล้วครับ")],
    )
    with pytest.raises(LineOaRefused) as exc_info:
        drv_ok.send_bubbles("Synth User", ["ตอบซ้ำ"])
    assert exc_info.value.kind == "already_replied"

    # `test-text` CLI outputs valid JSON with zero violations
    rc_tt = main(["--state-dir", str(state_dir), "test-text", "ขอลิงก์สมัคร Exness ครับ"])
    assert rc_tt == 0
    tt_out = json.loads(capsys.readouterr().out)
    assert tt_out["stage"] == "line_handoff_exness_signup_link"
    assert tt_out["violations"] == []
    assert DEFAULT_BL_EXNESS_SIGNUP_URL in tt_out["bubbles"]


def test_exness_number_only_after_the_form_refused_the_link():
    """CEO Q-20261224-1534-3378: short link first; the number is the cushion."""
    asked = [{"direction": "in", "text": "ขอลิงก์ย้ายพาร์ทเนอร์ Exness ครับ"}]
    sent = asked + [{"direction": "out", "text": t} for t in plan_bl_line_oa_turn(asked).bubbles]
    for refused in ("วางลิงก์ไม่ได้ครับ", "ลิ้งใช้ไม่ได้", "มันให้ใส่แค่ตัวเลข", "ขอเลขพาร์ทเนอร์ครับ"):
        d = plan_bl_line_oa_turn(sent + [{"direction": "in", "text": refused}])
        assert d.stage == "exness_link_refused_number", refused
        assert d.bubbles[-1] == DEFAULT_BL_EXNESS_PARTNER_ID
        _assert_clean_bl_bubbles(d.bubbles)
    for other in ("ส่งคำขอแล้วครับ รอเมล", "โอเคครับ"):
        d = plan_bl_line_oa_turn(sent + [{"direction": "in", "text": other}])
        assert not any(DEFAULT_BL_EXNESS_PARTNER_ID in b for b in d.bubbles), other
    # The link was not sent yet: a request for the number gets the link steps, not the number.
    d = plan_bl_line_oa_turn([{"direction": "in", "text": "ขอเลขพาร์ทเนอร์ Exness ครับ"}])
    assert not any(DEFAULT_BL_EXNESS_PARTNER_ID in b for b in d.bubbles)


def test_money_missing_own_team_and_exness_login_form():
    # Missing money goes straight to a human.
    d_money = plan_bl_line_oa_turn([{"direction": "in", "text": "เงินฝากยังไม่เข้าเลยครับ"}])
    assert d_money.action == "needs_human"
    assert d_money.stage == "escalate_money_missing"
    assert d_money.reason == "money_missing"

    # Questions about the customer's own downline/team go straight to a human.
    d_team = plan_bl_line_oa_turn([{"direction": "in", "text": "ถ้าย้ายพาร์ทเนอร์ ลูกทีมของผมจะเป็นยังไงครับ"}])
    assert d_team.action == "needs_human"
    assert d_team.stage == "escalate_coo_unknown_question"
    assert d_team.reason == "own_team_income"

    # Exness login-form question gets the taught reply only for Exness, not XM.
    login_q = "หน้านี้ช่องอีเมลกับรหัสผ่านต้องกรอกอะไรครับ Exness"
    d_login = plan_bl_line_oa_turn([{"direction": "in", "text": login_q}])
    assert d_login.action == "reply"
    assert d_login.stage == "kb_exness_login_form"
    _assert_clean_bl_bubbles(d_login.bubbles)

    xm_q = "หน้านี้ช่องอีเมลกับรหัสผ่านต้องกรอกอะไรครับ XM"
    d_xm = plan_bl_line_oa_turn([{"direction": "in", "text": xm_q}])
    assert d_xm.stage != "kb_exness_login_form"


def test_outbound_image_promise_is_blocked_without_flagging_customer_requests():
    from tools.bl_line_oa.engine import promises_image_send, validate_bl_line_oa_bubbles
    from tools.care_runner import _build_channel_prompts, _hold_reason
    from lib.care.channels import get_channel_profile

    bad_examples = (
        "เดี๋ยวผมส่งรีวิวบางส่วนให้ดูนะครับ",
        "เดี๋ยวแอดมินส่งรีวิวให้ชมครับ",
        "เดี๋ยวส่งรูปรีวิวให้ดูนะครับ",
        "ผมจะแนบภาพตัวอย่างให้ครับ",
        "ส่งภาพรีวิวให้ดูนะครับ",
        "รูปตัวอย่างด้านล่างครับ",
        "เดี๋ยวแคปหน้าจอให้ดูนะครับ",
        "I will send you a screenshot shortly",
        "Let me attach a review image",
    )
    for text in bad_examples:
        assert promises_image_send(text), text
        assert "forbidden_image_promise" in validate_bl_line_oa_bubbles([text]), text
        assert _hold_reason("reply", [text], account_slug="mooniex") == "image_promise", text
        assert _hold_reason("reply", [text], account_slug="black_liquidity") == "bl_gate:forbidden_image_promise", text

    ok_examples = (
        "รบกวนส่งรูปสลิปมาให้แอดมินเช็กครับ",
        "ส่งรูปมาให้ดูหน่อยครับ",
        "รบกวนส่งภาพหน้าจอมาให้แอดมินครับ",
        "ส่งรูปหน้าจอมาในแชทนี้ได้เลยครับ",
        "ในแชท TikTok ส่งรูปไม่ได้ครับ",
        "ส่งลิงก์สมัคร Exness สำหรับรับรีเบตของช่องให้ด้านล่างนี้เลยครับ",
    )
    for text in ok_examples:
        assert not promises_image_send(text), text
        assert "forbidden_image_promise" not in validate_bl_line_oa_bubbles([text]), text
        assert _hold_reason("reply", [text], account_slug="mooniex") is None, text

    for slug in ("black_liquidity", "mooniex"):
        sys_prompt, _ = _build_channel_prompts(
            get_channel_profile(slug),
            customer_id="U_TEST",
            display_name="Test",
            history_data={},
            events_data=[],
            media_files=[],
            gate_error_feedback=None,
        )
        assert "NEVER promise to send a picture" in sys_prompt or "Never promise to send a picture" in sys_prompt
