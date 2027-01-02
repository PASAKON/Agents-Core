"""Tests for CEO ruling Q-20261226-1644-9e5a (2026-12-26) in LuNar / bl_dm.

Covers:
1. Partner API outage holding ack never blames the broker ('ระบบเช็กพาร์ทเนอร์ของเราขัดข้องชั่วคราว').
2. Usage / MT5 connection help goes step-by-step, invites screenshots, reminds to mask password.
3. Deposit / withdrawal support guidance directs to XM @xmsupport / Exness 'ติดต่อแอดมิน', offers
   a copy-paste draft (strictly necessary info only), and commits to follow up on the outcome,
   without breaking existing missing-money or untaught-fee escalations.
4. Manual approved BL TikTok DM reply card pipe (`card-reply` / `send-reply`): validation,
   `--from-run-card` + live gate enforcement, `--after` stale-room guard, ledger recording,
   and single-attempt idempotency.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.bl_dm import cli
from tools.bl_dm.browser import (
    EXIT_ERROR,
    EXIT_LIVE_REFUSED,
    EXIT_OK,
    DmMessage,
    DmRefused,
    LiveGateBlocked,
    ThreadState,
)
from tools.bl_dm.channel import DEFAULT_CHANNEL
from tools.bl_dm.ledger import DMLedger
from tools.bl_dm.lunar import (
    EXNESS_OFFICIAL_SUPPORT_KEYWORD,
    MT5_USAGE_SUPPORT_BUBBLES,
    PARTNER_API_OUTAGE_HOLDING_ACK,
    PARTNER_API_OUTAGE_HOLDING_ACK_BUBBLES,
    XM_OFFICIAL_SUPPORT_LINE,
    build_deposit_withdrawal_support_bubbles,
    build_usage_mt5_support_bubbles,
    plan_lunar_turn,
    plan_lunar_turn_or_agno,
    validate_lunar_bubbles,
    validate_lunar_reply,
)


def _dm(*texts: str) -> list[dict]:
    return [
        {"side": "peer" if (len(texts) - i) % 2 else "admin", "text": t}
        for i, t in enumerate(texts)
    ]


def test_partner_api_outage_holding_ack_never_blames_broker() -> None:
    dec = plan_lunar_turn(
        _dm("ใช้ Exness อยู่ครับ", "ครับ", "12345678"),
        mt5_verifier=lambda _broker, _acct: None,
    )
    assert dec.action == "needs_human"
    assert dec.stage == "stage4_verify_pending_api"
    assert dec.reason == "verify_mt5:exness:12345678"
    assert dec.bubbles == PARTNER_API_OUTAGE_HOLDING_ACK_BUBBLES
    assert "ระบบเช็กพาร์ทเนอร์ของเราขัดข้องชั่วคราว" in dec.reply_text
    assert "ระบบเช็กของโบรกเกอร์" not in dec.reply_text
    assert "โบรกเกอร์ขัดข้อง" not in dec.reply_text
    assert validate_lunar_bubbles(dec.bubbles) == []
    assert validate_lunar_reply(dec.reply_text) == []
    assert cli._DM_HOLDING_ACK_RE.search(PARTNER_API_OUTAGE_HOLDING_ACK)


@pytest.mark.parametrize(
    "text",
    [
        "เชื่อม MT5 ไม่ได้ครับ",
        "ล็อกอิน MT5 ไม่ได้",
        "เข้าแอปเทรดไม่ได้ครับ",
        "ใช้งานแอปไม่เป็นครับ",
        "MT5 invalid account ครับ",
    ],
)
def test_usage_mt5_issue_guides_step_by_step_with_screenshot_and_mask_password(text: str) -> None:
    def _never(_url: str, _payload: dict) -> dict:
        raise AssertionError("deterministic support rule must not call model")

    for dec in (
        plan_lunar_turn(_dm(text)),
        plan_lunar_turn_or_agno(_dm(text), agno_url="http://agno.invalid", agno_transport=_never),
    ):
        assert dec.action == "reply"
        assert dec.stage == "kb_mt5_usage_support"
        assert dec.bubbles == MT5_USAGE_SUPPORT_BUBBLES == build_usage_mt5_support_bubbles()
        assert "ทีละขั้นตอน" in dec.reply_text
        assert "แคปหน้าจอ" in dec.reply_text
        assert "ปิดรหัสผ่าน" in dec.reply_text
        assert validate_lunar_bubbles(dec.bubbles) == []


def test_deposit_withdrawal_support_guidance_helpers_and_routing() -> None:
    xm = build_deposit_withdrawal_support_bubbles("xm")
    ex = build_deposit_withdrawal_support_bubbles("exness")
    any_b = build_deposit_withdrawal_support_bubbles(None)

    assert XM_OFFICIAL_SUPPORT_LINE in "\n".join(xm)
    assert "ร่างข้อความ" in "\n".join(xm)
    assert "ตามให้" in "\n".join(xm)
    assert validate_lunar_bubbles(xm) == []

    assert EXNESS_OFFICIAL_SUPPORT_KEYWORD in "\n".join(ex)
    assert "ร่างข้อความ" in "\n".join(ex)
    assert "ตามให้" in "\n".join(ex)
    assert validate_lunar_bubbles(ex) == []

    assert XM_OFFICIAL_SUPPORT_LINE in "\n".join(any_b)
    assert EXNESS_OFFICIAL_SUPPORT_KEYWORD in "\n".join(any_b)
    assert validate_lunar_bubbles(any_b) == []

    d_xm = plan_lunar_turn(_dm("ปัญหาเรื่องฝากถอน XM ติดต่อใครครับ"))
    assert d_xm.action == "reply"
    assert d_xm.stage == "kb_deposit_withdrawal_support"
    assert XM_OFFICIAL_SUPPORT_LINE in d_xm.reply_text

    d_ex = plan_lunar_turn(_dm("ติดปัญหาเรื่องถอนเงิน Exness แจ้งซัพพอร์ตช่องทางไหนครับ"))
    assert d_ex.action == "reply"
    assert d_ex.stage == "kb_deposit_withdrawal_support"
    assert EXNESS_OFFICIAL_SUPPORT_KEYWORD in d_ex.reply_text


@pytest.mark.parametrize(
    "text,expected_stage",
    [
        ("ฝากเงินแล้วหายครับ", "escalate_money_missing"),
        ("เงินฝากไม่เข้าครับ", "escalate_money_missing"),
        ("my deposit is missing", "escalate_money_missing"),
        ("ฝากเงินขั้นต่ำเท่าไหร่ครับ", "escalate_coo_unknown_question"),
        ("ถ้าถอนเงินผ่านเหรียญ USDT ใช้เชนไหนเสียค่าธรรมเนียมน้อยสุดครับ", "escalate_coo_unknown_question"),
    ],
)
def test_support_guidance_never_overrides_missing_money_or_fee_escalations(
    text: str, expected_stage: str
) -> None:
    dec = plan_lunar_turn(_dm(text))
    assert dec.action == "needs_human"
    assert dec.stage == expected_stage
    assert dec.reply_text == ""


class _FakeReplyBrowser:
    def __init__(self, *, dry_run: bool = False, last_text: str = "สวัสดีครับ") -> None:
        self.dry_run = dry_run
        self.last_text = last_text
        self.calls: list[tuple] = []

    def read_conversation(self, conv_id: str, *, allow_unread: bool = False, folder: str = "auto") -> ThreadState:
        return ThreadState(
            handle="demo_trader",
            exists=True,
            messages=[DmMessage(direction="in", kind="text", text=self.last_text)],
            folder="inbox",
            conv_id=conv_id,
        )

    def read_thread(self, handle: str) -> ThreadState:
        return self.read_conversation("cid-1")

    def reply_conversation(self, conv_id: str, parts, *, folder: str = "auto", allow_after_out: bool = False) -> dict:
        self.calls.append(("reply_conversation", conv_id, list(parts), folder, allow_after_out))
        return {"conv_id": conv_id, "handle": "demo_trader", "parts": list(parts), "sent_parts": len(parts), "status": "sent"}

    def send_dm(self, handle: str, parts, *, allow_existing: bool = False, allow_after_out: bool = False) -> dict:
        self.calls.append(("send_dm", handle, list(parts), allow_existing, allow_after_out))
        return {"handle": handle, "parts": list(parts), "sent_parts": len(parts), "status": "sent"}

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "kwargs",
    [
        {"conv_id": "", "handle": "", "bubbles": ["สวัสดีครับ"]},
        {"conv_id": "123", "handle": "", "bubbles": []},
        {"conv_id": "123", "handle": "", "bubbles": ["a"] * 7},
        {"conv_id": "123", "handle": "", "bubbles": [" line "]},
        {"conv_id": "123", "handle": "", "bubbles": ["line1\nline2"]},
        {"conv_id": "123", "handle": "", "bubbles": ["ก" * 301]},
        {"conv_id": "123", "handle": "", "bubbles": ["สวัสดี\u202eครับ"]},
        {"conv_id": "123", "handle": "", "bubbles": ["สวัสดี 😊"]},
        {"conv_id": "123", "handle": "", "bubbles": ["ดูที่ example.com เลยครับ"]},
        {"conv_id": "123", "handle": "", "bubbles": ["คืนให้ 50% ครับ"]},
        {"conv_id": "123", "handle": "", "bubbles": ["สวัสดีครับ — แอดมิน"]},
    ],
)
def test_check_approved_reply_args_rejects_bad_inputs(kwargs: dict) -> None:
    assert cli.check_approved_reply_args(**kwargs) != ""


def test_build_send_reply_command_and_ask_run_argv() -> None:
    cmd = cli.build_send_reply_command(
        channel_slug="black_liquidity",
        conv_id="77001",
        handle="@demo_trader",
        after="-test last line",
        bubbles=["รับทราบครับ", "แคปหน้าจอส่งมาได้ครับ ปิดรหัสผ่านไว้ก่อนนะครับ"],
    )
    assert "BL_DM_LIVE=1" in cmd
    assert "--from-run-card" in cmd
    assert "--live" in cmd
    assert shlex.quote("--after=-test last line") in cmd
    assert shlex.quote("--handle=demo_trader") in cmd

    argv = cli.build_approved_reply_ask_run_argv(
        channel_slug="black_liquidity",
        conv_id="77001",
        handle="@demo_trader",
        after="สวัสดีครับ",
        bubbles=["รับทราบครับ"],
        why="ตอบเคสฝากถอนที่อนุมัติแล้ว",
    )
    assert "create" in argv
    assert argv[argv.index("--risk") + 1] == "red"
    assert argv[argv.index("--host") + 1] == "contabo"
    assert argv[argv.index("--command") + 1] == cli.build_send_reply_command(
        channel_slug="black_liquidity",
        conv_id="77001",
        handle="@demo_trader",
        after="สวัสดีครับ",
        bubbles=["รับทราบครับ"],
    )


def test_send_reply_guards_dry_run_stale_after_and_idempotency(tmp_path: Path, monkeypatch, capsys) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "LIVE_APPROVED").write_text("Q-20261226-1644-9e5a\n", encoding="utf-8")

    # CLI refuses --live without --from-run-card before even opening the browser
    rc = cli.main([
        "send-reply",
        "--state-dir", str(state_dir),
        "--conv-id", "77001",
        "--bubble", "รับทราบครับ",
        "--live",
    ])
    assert rc == EXIT_LIVE_REFUSED
    assert "from-run-card" in capsys.readouterr().out

    # CLI refuses --live --from-run-card without BL_DM_LIVE=1
    monkeypatch.delenv("BL_DM_LIVE", raising=False)
    rc2 = cli.main([
        "send-reply",
        "--state-dir", str(state_dir),
        "--conv-id", "77001",
        "--bubble", "รับทราบครับ",
        "--live",
        "--from-run-card",
    ])
    assert rc2 == EXIT_LIVE_REFUSED
    assert "BL_DM_LIVE=1" in capsys.readouterr().out

    # card-reply prints command cleanly and rejects bad bubble
    rc_bad = cli.main([
        "card-reply",
        "--state-dir", str(state_dir),
        "--conv-id", "77001",
        "--bubble", "เข้า example.com ครับ",
    ])
    assert rc_bad == EXIT_ERROR
    capsys.readouterr()

    rc_card = cli.main([
        "card-reply",
        "--state-dir", str(state_dir),
        "--conv-id", "77001",
        "--handle", "@demo_trader",
        "--after", "สวัสดีครับ",
        "--bubble", "รับทราบครับ",
    ])
    assert rc_card == EXIT_OK
    card_out = json.loads(capsys.readouterr().out)
    assert "--from-run-card" in card_out["command"]

    with DMLedger(state_dir, ledger_filename=DEFAULT_CHANNEL.ledger_filename) as ledger:
        # Stale --after refuses before claiming or sending
        b_stale = _FakeReplyBrowser(dry_run=False, last_text="ข้อความใหม่ที่เพิ่งเข้ามา")
        with pytest.raises(DmRefused, match="last_message_changed"):
            cli.run_approved_reply(
                channel=DEFAULT_CHANNEL,
                state_dir=state_dir,
                ledger=ledger,
                browser=b_stale,
                conv_id="77001",
                handle="demo_trader",
                after="สวัสดีครับ",
                bubbles=["รับทราบครับ"],
                live=True,
                from_run_card=True,
                env={"BL_DM_LIVE": "1"},
            )
        assert b_stale.calls == []

        # Dry-run never claims or sends
        b_dry = _FakeReplyBrowser(dry_run=True, last_text="สวัสดีครับ")
        res_dry = cli.run_approved_reply(
            channel=DEFAULT_CHANNEL,
            state_dir=state_dir,
            ledger=ledger,
            browser=b_dry,
            conv_id="77001",
            handle="demo_trader",
            after="สวัสดีครับ",
            bubbles=["รับทราบครับ"],
            live=False,
            from_run_card=False,
        )
        assert res_dry["status"] == "dry_run"
        assert b_dry.calls == []

        # Live without --from-run-card raises LiveGateBlocked
        with pytest.raises(LiveGateBlocked):
            cli.run_approved_reply(
                channel=DEFAULT_CHANNEL,
                state_dir=state_dir,
                ledger=ledger,
                browser=_FakeReplyBrowser(dry_run=False),
                conv_id="77001",
                handle="demo_trader",
                after="สวัสดีครับ",
                bubbles=["รับทราบครับ"],
                live=True,
                from_run_card=False,
                env={"BL_DM_LIVE": "1"},
            )

        ledger.upsert_conversation("demo_trader", external_id="77001", stage="replied")
        ledger.mark_needs_human("demo_trader", "account_issue")

        # First live send succeeds and records to ledger
        b_live = _FakeReplyBrowser(dry_run=False, last_text="สวัสดีครับ")
        res_live = cli.run_approved_reply(
            channel=DEFAULT_CHANNEL,
            state_dir=state_dir,
            ledger=ledger,
            browser=b_live,
            conv_id="77001",
            handle="demo_trader",
            after="สวัสดีครับ",
            bubbles=["รับทราบครับ"],
            live=True,
            from_run_card=True,
            env={"BL_DM_LIVE": "1"},
        )
        assert res_live["status"] == "sent"
        assert res_live["sent_parts"] == 1
        assert len(b_live.calls) == 1
        # the human answer closes the escalation, so the customer's next picture is captured again
        assert ledger.get_conversation(user_handle="demo_trader")["needs_human"] == 0

        # Second attempt with same payload is blocked by reconciled completion marker
        with pytest.raises(DmRefused, match="already_reconciled"):
            cli.run_approved_reply(
                channel=DEFAULT_CHANNEL,
                state_dir=state_dir,
                ledger=ledger,
                browser=b_live,
                conv_id="77001",
                handle="demo_trader",
                after="สวัสดีครับ",
                bubbles=["รับทราบครับ"],
                live=True,
                from_run_card=True,
                env={"BL_DM_LIVE": "1"},
            )
        assert len(b_live.calls) == 1


def test_lock_refusal_does_not_use_up_the_single_attempt(tmp_path, monkeypatch) -> None:
    class LockedBrowser:
        dry_run = False

        def _acquire_home_lock(self):
            raise ValueError("owner must be a session or task id")

        def reply_conversation(self, *_a, **_k):
            raise AssertionError("must not send without the browser lock")

    monkeypatch.setattr(cli, "check_live_gate", lambda *_a, **_k: (True, ""))
    with pytest.raises(ValueError, match="owner must be"):
        cli.run_approved_reply(
            channel=cli.DEFAULT_CHANNEL if hasattr(cli, "DEFAULT_CHANNEL") else __import__("tools.bl_dm.channel", fromlist=["x"]).DEFAULT_CHANNEL,
            state_dir=tmp_path, ledger=None, browser=LockedBrowser(), conv_id="0:1:2:3", handle="x",
            after=None, bubbles=["สวัสดีครับ"], live=True, from_run_card=True,
        )
    assert not list((tmp_path / "approved_replies").glob("*")) if (tmp_path / "approved_replies").exists() else True


def test_card_command_names_a_lock_owner() -> None:
    cmd = cli.build_send_reply_command(channel_slug="black_liquidity", conv_id="0:1:2:3", handle="x", after=None, bubbles=["ok"])
    assert "ORG_SESSION_ID=run-card-bl-dm" in cmd and "--lock-wait=240" in cmd


def test_peer_image_capture_skips_the_profile_picture() -> None:
    src = (Path(cli.__file__).parent / "browser.py").read_text(encoding="utf-8")
    assert "!im.closest('[data-e2e=\"chat-avatar\"]" in src or 'closest(\'[data-e2e="chat-avatar"]' in src
