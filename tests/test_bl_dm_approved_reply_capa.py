"""Regression tests for #215 CAPA Items 4 & 5 in tools/bl_dm/cli.py (card-reply / send-reply).

Covers:
- APPROVED_REPLY_CARD_TIMEOUT_S == 3600 and case-id-only card titles (zero customer @handle in --what/--does/--impact)
- Profile-first Gate-7 partial-bubble tail reconciliation (0 duplicate bubbles on retry, already_delivered, already_reconciled)
- approved_reply_card_flock (0o600), orphan run-card-bl-dm lock auto-clear, own_tab=True, and HomeLockHeld retry loop
"""
from __future__ import annotations

import argparse
import stat
from pathlib import Path
from typing import Any

import pytest

from tools.bl_dm import cli
from tools.bl_dm.browser import DmMessage, DmRefused, ThreadState
from tools.bl_dm.channel import DEFAULT_CHANNEL
from tools.bl_dm.ledger import DMLedger
from tools.home_lock import HomeLockHeld


def _make_state(tmp_path: Path) -> Path:
    sd = tmp_path / "state"
    sd.mkdir(parents=True, exist_ok=True)
    (sd / "LIVE_APPROVED").write_text("Q-20270102-1200-abcd\n", encoding="utf-8")
    return sd


def test_timeout_3600_and_case_id_only_card_summary_no_handle() -> None:
    assert cli.APPROVED_REPLY_CARD_TIMEOUT_S == 3600

    argv = cli.build_approved_reply_ask_run_argv(
        channel_slug="black_liquidity",
        conv_id="77001",
        handle="@some_user",
        after="สวัสดีครับ",
        bubbles=["รับทราบครับ", "ตรวจสอบให้แล้วครับ"],
        why="ตอบเคสที่อนุมัติแล้ว",
        case_id="#213",
    )
    assert argv[argv.index("--timeout") + 1] == "3600"
    assert argv[argv.index("--what") + 1] == "ส่ง TikTok DM เคส #213"
    for flag in ("--what", "--does", "--impact"):
        assert "some_user" not in argv[argv.index(flag) + 1]
    assert "--case-id=213" in argv[argv.index("--command") + 1]

    # Without case-id: channel slug only, still zero @handle.
    argv_no_case = cli.build_approved_reply_ask_run_argv(
        channel_slug="black_liquidity",
        conv_id="77001",
        handle="@private_trader",
        after="สวัสดีครับ",
        bubbles=["รับทราบครับ"],
        why="ตอบเคสที่อนุมัติแล้ว",
    )
    assert argv_no_case[argv_no_case.index("--what") + 1] == "ส่ง TikTok DM (black_liquidity)"
    assert "private_trader" not in argv_no_case[argv_no_case.index("--what") + 1]

    # Invalid case-id refused.
    with pytest.raises(ValueError, match="invalid --case-id"):
        cli.build_send_reply_command(
            channel_slug="black_liquidity",
            conv_id="77001",
            handle="demo",
            after="",
            bubbles=["ok"],
            case_id="@bad handle",
        )


def test_partial_bubble_gate7_resumes_suffix_and_marks_reconciled(tmp_path: Path) -> None:
    sd = _make_state(tmp_path)
    parts = ["ข้อความหนึ่งครับ", "ข้อความสองครับ", "ข้อความสามครับ", "ข้อความสี่ครับ"]
    calls: list[tuple[str, Any]] = []

    class _PartialBrowser:
        dry_run = False

        def _acquire_home_lock(self) -> None:
            calls.append(("lock", True))

        def read_thread(self, handle: str) -> ThreadState:
            calls.append(("read_thread", handle))
            return ThreadState(
                handle=handle,
                exists=True,
                messages=[
                    DmMessage(direction="in", kind="text", text="ขอสอบถามครับ"),
                    DmMessage(direction="out", kind="text", text=parts[0]),
                    DmMessage(direction="out", kind="text", text=parts[1]),
                ],
            )

        def read_conversation(self, *_a: Any, **_k: Any) -> ThreadState:
            raise AssertionError("profile-first read_thread succeeded; read_conversation must not run")

        def send_dm(self, handle: str, to_send: list[str], *, allow_existing: bool = False, allow_after_out: bool = False) -> dict[str, Any]:
            calls.append(("send_dm", (handle, list(to_send), allow_existing, allow_after_out)))
            return {"handle": handle, "parts": list(to_send), "sent_parts": len(to_send), "status": "sent"}

        def close(self) -> None:
            return None

    with DMLedger(sd, ledger_filename=DEFAULT_CHANNEL.ledger_filename) as ledger:
        ledger.upsert_conversation("demo_user", external_id="77001", stage="replied")
        ledger.mark_needs_human("demo_user", "account_issue")
        res = cli.run_approved_reply(
            channel=DEFAULT_CHANNEL,
            state_dir=sd,
            ledger=ledger,
            browser=_PartialBrowser(),
            conv_id="77001",
            handle="demo_user",
            after="ขอสอบถามครับ",
            bubbles=parts,
            case_id="#213",
            live=True,
            from_run_card=True,
            env={"BL_DM_LIVE": "1"},
        )
        assert res["status"] == "sent"
        assert res["reconcile_mode"] == "resumed_from_bubble_3"
        assert res["resumed_from_index"] == 2
        assert res["sent_parts"] == 2
        assert ("send_dm", ("demo_user", parts[2:], True, True)) in calls
        marker = sd / "approved_replies" / f"{res['key']}.reconciled"
        assert marker.is_file()
        assert stat.S_IMODE(marker.stat().st_mode) == 0o640
        assert ledger.get_conversation(user_handle="demo_user")["needs_human"] == 0


def test_already_delivered_sends_zero_and_blocks_subsequent_retry_and_ignores_peer_echo(tmp_path: Path) -> None:
    sd = _make_state(tmp_path)
    parts = ["ข้อหนึ่ง", "ข้อสอง", "ข้อสาม", "ข้อสี่"]
    calls: list[str] = []

    class _AlreadyDoneBrowser:
        dry_run = False

        def _acquire_home_lock(self) -> None:
            calls.append("lock")

        def read_thread(self, handle: str) -> ThreadState:
            calls.append("read_thread")
            return ThreadState(
                handle=handle,
                exists=True,
                messages=[DmMessage(direction="in", kind="text", text="สวัสดี")]
                + [DmMessage(direction="out", kind="text", text=p) for p in parts],
            )

        def send_dm(self, *_a: Any, **_k: Any) -> dict[str, Any]:
            raise AssertionError("must send 0 bubbles when already delivered")

        def close(self) -> None:
            return None

    with DMLedger(sd, ledger_filename=DEFAULT_CHANNEL.ledger_filename) as ledger:
        ledger.upsert_conversation("done_user", external_id="77002", stage="replied")
        ledger.mark_needs_human("done_user", "account_issue")
        res = cli.run_approved_reply(
            channel=DEFAULT_CHANNEL,
            state_dir=sd,
            ledger=ledger,
            browser=_AlreadyDoneBrowser(),
            conv_id="77002",
            handle="done_user",
            after="สวัสดี",
            bubbles=parts,
            live=True,
            from_run_card=True,
            env={"BL_DM_LIVE": "1"},
        )
        assert res["status"] == "sent"
        assert res["sent_parts"] == 0
        assert res["reconcile_mode"] == "already_delivered"
        assert (sd / "approved_replies" / f"{res['key']}.reconciled").is_file()
        assert ledger.get_conversation(user_handle="done_user")["needs_human"] == 0

        # Subsequent call refuses immediately with already_reconciled BEFORE touching the browser!
        class _UntouchedBrowser:
            dry_run = False

            def _acquire_home_lock(self) -> None:
                raise AssertionError("must refuse already_reconciled before lock/browser")

        with pytest.raises(DmRefused, match="already_reconciled"):
            cli.run_approved_reply(
                channel=DEFAULT_CHANNEL,
                state_dir=sd,
                ledger=ledger,
                browser=_UntouchedBrowser(),
                conv_id="77002",
                handle="done_user",
                after="สวัสดี",
                bubbles=parts,
                live=True,
                from_run_card=True,
                env={"BL_DM_LIVE": "1"},
            )

    # Peer echoing outbound text must NEVER trigger already_delivered or skip bubbles.
    peer_only = [DmMessage(direction="in", kind="text", text=p) for p in parts]
    assert cli._compute_tail_reconcile(peer_only, parts) == ("fresh", 0)


def test_flock_orphan_lock_autoclear_own_tab_and_home_lock_held_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sd = _make_state(tmp_path)
    monkeypatch.setenv("BL_DM_LIVE", "1")
    released: list[tuple[str, str | None]] = []
    sleeps: list[float] = []
    own_tabs: list[bool] = []
    attempts = {"n": 0}
    closed = {"n": 0}

    class _RetryBrowser:
        dry_run = False

        def __init__(self, fail_lock: bool) -> None:
            self.fail_lock = fail_lock

        def _acquire_home_lock(self) -> None:
            if self.fail_lock:
                raise HomeLockHeld(DEFAULT_CHANNEL.home_lock_key, {"owner": "bl-defense-daemon"})

        def read_thread(self, handle: str) -> ThreadState:
            return ThreadState(
                handle=handle,
                exists=True,
                messages=[DmMessage(direction="in", kind="text", text="สอบถามครับ")],
            )

        def send_dm(self, handle: str, to_send: list[str], *, allow_existing: bool = False, allow_after_out: bool = False) -> dict[str, Any]:
            return {"handle": handle, "parts": list(to_send), "sent_parts": len(to_send), "status": "sent"}

        def close(self) -> None:
            closed["n"] += 1

    def _builder(_args: Any, _cfg: Any, *, own_tab: bool = False) -> _RetryBrowser:
        own_tabs.append(own_tab)
        attempts["n"] += 1
        return _RetryBrowser(fail_lock=(attempts["n"] == 1))

    args = argparse.Namespace(
        state_dir=str(sd),
        conv_id="77003",
        handle="retry_user",
        after="สอบถามครับ",
        bubble=["ตอบกลับครับ"],
        folder="auto",
        allow_after_out=False,
        case_id="#215",
        live=True,
        from_run_card=True,
    )
    with DMLedger(sd, ledger_filename=DEFAULT_CHANNEL.ledger_filename) as ledger:
        out = cli.run_send_reply_card_serialized(
            args,
            {},
            channel=DEFAULT_CHANNEL,
            ledger=ledger,
            browser_builder=_builder,
            lock_releaser=lambda key, owner=None: released.append((key, owner)) or True,
            sleep_fn=sleeps.append,
            max_lock_attempts=10,
            lock_retry_sleep_s=15.0,
        )

    assert out["status"] == "sent"
    assert released == [(DEFAULT_CHANNEL.home_lock_key, "run-card-bl-dm")]
    assert own_tabs == [True, True]
    assert sleeps == [15.0]
    assert closed["n"] == 2
    flock_path = sd / ".approved_reply_card.flock"
    assert flock_path.is_file()
    assert stat.S_IMODE(flock_path.stat().st_mode) == 0o600
