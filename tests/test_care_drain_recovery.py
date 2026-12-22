"""Drain isolation, the cross-process tab lock, stale rows and the auto unlock. Made-up data, fake notifier."""
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tools import care_outbox, care_tab_lock

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def box(tmp_path):
    db = tmp_path / "care.db"
    conn, outbox, _ = care_outbox.open_runtime(db, account_slug="mooniex")
    yield db, outbox
    conn.close()


def _row(outbox, n):
    return outbox.enqueue(idempotency_key=f"k{n}", recipient_id=f"synth-{n}", recipient_display_name=f"Synth {n}",
                          message_kind="care_reply", payload=[{"type": "text", "text": "hi"}])[0]


def test_one_broken_chat_does_not_stop_the_queue(box, monkeypatch):
    db, outbox = box
    first, second, third = (_row(outbox, n) for n in range(3))

    class _Sender:
        def __init__(self, ob, *_a, **_k):
            self.ob = ob

        def process(self, rid):
            if rid == first:
                raise TimeoutError("before the claim")
            self.ob.claim_sending(rid, "oa_browser")
            if rid == second:
                raise TimeoutError("after the claim")
            self.ob.mark_sent(rid)
            return "sent_browser"

    monkeypatch.setattr(care_outbox, "BrowserSender", _Sender)

    class _Session:
        def switch_channel(self, _profile):
            return object(), 0.0

    res = care_outbox.drain_outbox_winbox(db_path=db, live=True, shared_session=_Session())
    assert res["outcomes"][third] == "sent_browser"
    assert [outbox.get(i)["state"] for i in (first, second, third)] == ["deferred", "failed", "sent"]
    assert second not in outbox.pending()


def test_stale_sending_is_reported_and_never_resent(box):
    _db, outbox = box
    rid = _row(outbox, 1)
    outbox.claim_sending(rid, "oa_browser")
    letters = []
    later = datetime.now(timezone.utc) + timedelta(minutes=20)
    res = care_outbox.sender_housekeeping(outbox, account_slug="mooniex", notify_fn=letters.append, now=later)
    assert res["stale_sending"] == [rid] and outbox.get(rid)["state"] == "failed"
    assert outbox.pending() == [] and len(letters) == 1
    care_outbox.sender_housekeeping(outbox, account_slug="mooniex", notify_fn=letters.append, now=later)
    assert len(letters) == 1


def test_waiting_row_is_alerted_once(box):
    _db, outbox = box
    _row(outbox, 1)
    letters = []
    for minutes in (5, 20, 40):
        care_outbox.sender_housekeeping(outbox, account_slug="mooniex", notify_fn=letters.append,
                                        now=datetime.now(timezone.utc) + timedelta(minutes=minutes))
    assert len(letters) == 1 and "terminal.mooniex.com/relay" in letters[0]


@pytest.mark.parametrize("reason,tab_back,enabled", [
    ("captcha", True, "true"),
    ("logout", True, "true"),
    ("captcha", False, "false"),
    ("warning", True, "false"),
    ("stopped_by_a_person", True, "false"),
])
def test_only_an_automatic_stop_is_undone(box, reason, tab_back, enabled):
    _db, outbox = box
    outbox.set_flags({care_outbox.SENDER_ENABLED_FLAG: "false", care_outbox.KILL_REASON_FLAG: reason})
    care_outbox.sender_housekeeping(outbox, account_slug="mooniex", notify_fn=lambda _m: None,
                                    probe_fn=lambda _slug: tab_back)
    assert outbox.get_flag(care_outbox.SENDER_ENABLED_FLAG) == enabled


def test_a_second_captcha_within_a_day_waits_for_a_person(box):
    _db, outbox = box
    now = datetime.now(timezone.utc)
    seen = []
    for hours in (0, 2, 25):
        outbox.set_flags({care_outbox.SENDER_ENABLED_FLAG: "false", care_outbox.KILL_REASON_FLAG: "captcha"})
        care_outbox.sender_housekeeping(outbox, account_slug="mooniex", notify_fn=lambda _m: None,
                                        probe_fn=lambda _slug: True, now=now + timedelta(hours=hours))
        seen.append(outbox.get_flag(care_outbox.SENDER_ENABLED_FLAG))
    assert seen == ["true", "false", "true"]


def test_a_trip_does_not_overwrite_a_stop_by_a_person(box):
    _db, outbox = box
    outbox.set_flags({care_outbox.SENDER_ENABLED_FLAG: "false", care_outbox.KILL_REASON_FLAG: "stopped_by_a_person"})
    sender = care_outbox.BrowserSender.__new__(care_outbox.BrowserSender)
    sender.outbox, sender.alert_coo = outbox, lambda _m: None
    sender._trip_kill_switch("captcha")
    assert outbox.get_flag(care_outbox.KILL_REASON_FLAG) == "stopped_by_a_person"


def test_a_stop_by_a_person_stays(box):
    _db, outbox = box
    outbox.set_flag(care_outbox.KILL_REASON_FLAG, "captcha")
    outbox.set_flag(care_outbox.SENDER_ENABLED_FLAG, "false")      # seconds later, with its own timestamp
    care_outbox.sender_housekeeping(outbox, account_slug="mooniex", notify_fn=lambda _m: None,
                                    probe_fn=lambda _slug: True)
    assert outbox.get_flag(care_outbox.SENDER_ENABLED_FLAG) == "false"


def test_tab_lock_holds_across_processes_and_reenters_in_one(tmp_path, monkeypatch):
    monkeypatch.setenv("CARE_TAB_LOCK_DIR", str(tmp_path))
    other = [sys.executable, "-c",
             "from tools.care_tab_lock import tab_lock, TabBusy\n"
             "try:\n    with tab_lock(1, wait_s=0.3): print('got')\n"
             "except TabBusy: print('busy')"]

    def run():
        return subprocess.run(other, cwd=ROOT, capture_output=True, text=True, timeout=120).stdout.strip()

    with care_tab_lock.tab_lock(1):
        with care_tab_lock.tab_lock(1, wait_s=0.1):
            assert run() == "busy"
        assert run() == "busy"
    assert run() == "got"
