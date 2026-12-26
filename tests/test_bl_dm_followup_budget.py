"""defense's sibling `followup`: its own time budget and no second send. Fake clock and pages, made-up data."""
from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest

from tools.bl_dm import cli
from tools.bl_dm.browser import DmMessage, ThreadState
from tools.bl_dm.ledger import DMLedger

NOW = datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc)
HANDLES = [f"synth_{i}" for i in range(5)]


class Browser:
    dry_run = False

    def __init__(self):
        self.read: list[str] = []
        self.sent: list[str] = []

    def read_conversation(self, conv_id, *, allow_unread=False, folder="auto"):
        self.read.append(conv_id)
        return ThreadState(handle=conv_id, conv_id=conv_id, exists=True, messages=[
            DmMessage(direction="out", kind="text", text="สวัสดีครับ เคยขอรับเงินคืนรีเบตมาก่อนไหมครับ")])

    def check_pace(self, **_kw):
        return True, "", 0.0

    def reply_conversation(self, conv_id, parts, *, folder="auto", allow_after_out=False):
        self.sent.append(conv_id)
        return {"status": "sent"}


def seed(tmp_path):
    ledger = DMLedger(tmp_path)
    for h in HANDLES:
        conv = ledger.upsert_conversation(h, external_id=h, intent="rebate", stage="intent_matched",
                                          now_iso="2026-12-15T20:00:00Z")
        ledger.record_message(conversation_id=conv["id"], user_handle=h, direction="out", mode="defense",
                              text="สวัสดีครับ", status="sent", ts="2026-12-15T20:00:00Z")
    return ledger


def follow(ledger, browser, **kw):
    kw.setdefault("live", False)
    return cli.run_followup(ledger=ledger, config={}, browser=browser, private_vars={}, now=NOW, **kw)


def test_it_stops_before_a_read_when_time_is_short(tmp_path):
    with seed(tmp_path) as ledger:
        browser = Browser()
        out = follow(ledger, browser, time_left=lambda: 5.0)
        assert out["stopped_reason"] == "time_budget" and browser.read == []


def test_successive_runs_reach_every_due_thread(tmp_path):
    """Threads that never turn into a send must not hold the front of the queue for ever."""
    with seed(tmp_path) as ledger:
        browser = Browser()

        def nothing_there(conv_id, **_kw):
            browser.read.append(conv_id)
            return ThreadState(handle=conv_id, conv_id=conv_id, exists=False, messages=[])

        browser.read_conversation = nothing_there
        for _ in range(3):
            follow(ledger, browser, live=True, limit=2, max_dom_reads=2)
        assert set(browser.read) == set(HANDLES)


def test_a_send_cut_off_by_a_kill_is_never_sent_again(tmp_path):
    with seed(tmp_path) as ledger:
        browser = Browser()

        def killed(*_a, **_kw):
            raise KeyboardInterrupt                      # the process dies in the middle of the send

        browser.reply_conversation = killed
        with pytest.raises(KeyboardInterrupt):
            follow(ledger, browser, live=True, limit=1)
        victim = browser.read[0]
        ledger.set_meta(cli.FOLLOWUP_CURSOR_KEY, victim)
        again = Browser()
        out = follow(ledger, again, live=True, limit=1)
        assert again.sent == [] and out["checked"][-1]["reason"] == "needs_person:interrupted_send"
        assert ledger.get_conversation(user_handle=victim)["followup_count"] == 1


def test_the_hard_stop_prints_a_result_and_exits_zero(monkeypatch, capsys):
    codes: list[int] = []
    monkeypatch.setattr(cli, "_hard_exit", codes.append)
    progress = {"checked": [{"user_handle": "synth_0"}], "sending": True, "live": False}
    disarm = cli._start_followup_hard_stop(0.05, progress, None)
    time.sleep(0.4)
    assert codes == []                                   # never cuts a send in two
    progress["sending"] = False
    for _ in range(100):
        if codes:
            break
        time.sleep(0.05)
    disarm()
    assert codes == [cli.EXIT_OK] and '"stopped_reason": "time_budget"' in capsys.readouterr().out


def test_a_backlog_of_cold_threads_never_holds_up_one_that_is_due(tmp_path):
    """24 Dec: 70 threads up to a week old took every run, so nobody ever got a follow-up."""
    with DMLedger(tmp_path) as ledger:
        def add(handle, last_out, *, last_in="2026-12-01T00:00:00Z", stage="intent_matched"):
            conv = ledger.upsert_conversation(handle, external_id=handle, intent="rebate", stage=stage, now_iso=last_out)
            ledger.mark_user_message_window(handle, msg_ts=last_in)
            ledger.record_message(conversation_id=conv["id"], user_handle=handle, direction="out", mode="defense",
                                  text="สวัสดีครับ", status="sent", ts=last_out)

        for i in range(40):
            add(f"cold_{i}", "2026-12-10T00:00:00Z")
        add("customer_spoke_last", "2026-12-15T20:00:00Z", last_in="2026-12-15T21:00:00Z")
        add("never_answered_first_dm", "2026-12-15T20:00:00Z", stage="dm_first_sent")
        add("too_early", "2026-12-16T20:00:00Z")
        add("due_later", "2026-12-15T22:00:00Z")
        add("due_sooner", "2026-12-14T22:00:00Z")

        due, not_due = cli.filter_due_followup_candidates(ledger.list_followup_candidates(), NOW)
        assert [c["user_handle"] for c in due] == ["due_sooner", "due_later"]
        assert [c["user_handle"] for c in not_due] == ["too_early"]

        browser = Browser()
        out = follow(ledger, browser, live=True)
        assert browser.sent == ["due_sooner", "due_later"] and out["followed_up_count"] == 2
