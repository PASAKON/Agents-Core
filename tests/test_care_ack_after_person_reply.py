"""A customer who writes back after a person answered gets one acknowledgement, not silence (CEO 2026-12-25)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tools import care_outbox, care_runner

T0 = datetime(2026, 12, 24, 16, 0, tzinfo=timezone.utc)
ACK = "ได้รับเลขบัญชีแล้วครับ เดี๋ยวแอดมินตรวจสอบให้นะครับ"
PERSON = "ตรวจสอบครบแล้วครับ รบกวนแจ้งอีเมลในแชตนี้ได้เลยครับ"
OUR_ACK = {"direction": "out", "text": ACK}
PERSON_OUT = {"direction": "out", "text": PERSON}


def _in(text):
    return {"direction": "in", "text": text}


@pytest.fixture(params=["mooniex", "black_liquidity"])
def chat(request, tmp_path, monkeypatch):
    letters, calls, ids = [], [], iter(range(1, 99))
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **kw: letters.append(kw) or True)
    db = tmp_path / "care.db"

    def say(minute, text, thread=None, kind="text"):
        at = T0 + timedelta(minutes=minute)
        row = {"id": next(ids), "sender_id": "Usynth", "display_name": "Synth", "status": "ready", "message_type": kind,
               "payload": {"text": text}, "created_at": (at - timedelta(seconds=100)).isoformat()}
        if thread is not None:
            row["oa_messages"] = thread
        care_runner.run_hourly_batch(
            db_path=db, account_slug=request.param, live_send=False, force_outside_hours=True,
            fetch_ready_fn=lambda **k: {"ok": True, "rows": [row]},
            turn_fn=lambda **kw: calls.append(kw) or {"action": "escalate", "bubbles": [ACK], "reason": "check"},
            mark_done_fn=lambda ids: None, drain_fn=lambda **k: {"ok": True}, clock_fn=lambda: at)
        with sqlite3.connect(db) as conn:
            return [json.loads(r[0])[0]["text"] for r in conn.execute("SELECT payload_json FROM care_outbox ORDER BY id")]

    say.letters, say.calls = letters, calls
    assert len(say(0, "เช็กพอร์ต 990011223 ครับ")) == 1
    return say


def test_one_ack_after_a_person_replied_then_silence(chat):
    thread = [_in("เช็กพอร์ต"), OUR_ACK, PERSON_OUT, _in("ไม่ใช่พอร์ตนี้ครับ")]
    out = chat(20, "ไม่ใช่พอร์ตนี้ครับ", thread)
    assert len(out) == 2 and "แอดมินขอตรวจสอบ" in out[-1]
    assert len(chat.calls) == 1 and len(chat.letters) == 2  # no model call, the COO still gets the case
    # The thread now ends with that acknowledgement, and once more with an old capture that lacks it.
    sent = {"direction": "out", "text": "รับเรื่องแล้วครับ แอดมินขอตรวจสอบให้สักครู่นะครับ"}
    assert len(chat(25, "พอร์ตใหญ่ครับ", [*thread, sent, _in("พอร์ตใหญ่ครับ")])) == 2
    assert len(chat(28, "พอร์ตใหญ่ครับผม", thread)) == 2


def test_an_image_is_acknowledged_as_an_image(chat):
    out = chat(20, "", [OUR_ACK, PERSON_OUT], kind="image")
    assert len(out) == 2 and "ได้รับรูปแล้วครับ" in out[-1]


@pytest.mark.parametrize("text", ["ขอบคุณครับ", "โอเคครับ", ""])
def test_a_bare_thanks_gets_no_ack(chat, text):
    assert len(chat(20, text, [OUR_ACK, PERSON_OUT, _in(text)])) == 1


@pytest.mark.parametrize("thread", [None, [], [OUR_ACK, _in("รอนานไหมครับ")]])
def test_without_a_person_the_single_ack_rule_stands(chat, thread):
    assert len(chat(20, "รอนานไหมครับ", thread)) == 1
