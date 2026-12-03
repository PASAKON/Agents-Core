"""CEO 3 Dec (Q-20261203-0741-4815): money/QR/%/back-pay drafts and escalations are held, plain replies send."""
import sqlite3

import pytest

from tools import care_outbox, care_runner


def _run(tmp_path, monkeypatch, decision):
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda: None)
    letters = []
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **k: letters.append(k) or True)
    monkeypatch.setattr(care_runner, "_stage_customer_media", lambda *a, **k: (str(tmp_path), []))
    rows = [{"id": 1, "sender_id": "Ucust", "message_type": "text", "payload": {"text": "สวัสดี"},
             "status": "ready", "created_at": "2026-12-03T06:00:00+00:00"}]
    db = tmp_path / "rt.db"
    res = care_runner.run_hourly_batch(
        db_path=db, live_send=False, force_outside_hours=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": rows},
        turn_fn=lambda **k: dict(decision),
        mark_done_fn=lambda ids: None,
        drain_fn=lambda **k: {"ok": True},
    )
    conn = sqlite3.connect(db)
    states = conn.execute("SELECT state, last_error FROM care_outbox WHERE message_kind='care_reply'").fetchall()
    return res, states, letters


def test_plain_reply_stays_queued(tmp_path, monkeypatch):
    res, states, letters = _run(tmp_path, monkeypatch, {"action": "reply", "bubbles": ["ได้เลยครับ แอดมินดูให้นะครับ"]})
    assert [s for s, _ in states] == ["queued"] and letters == []


@pytest.mark.parametrize("text", ["รีเบตเข้า MyWallet วันถัดไปครับ", "ส่ง QR มาได้เลยครับ", "ยังไม่ได้โอนครับ"])
def test_money_draft_is_held_and_sent_to_coo(tmp_path, monkeypatch, text):
    res, states, letters = _run(tmp_path, monkeypatch, {"action": "reply", "bubbles": [text]})
    (state, err), = states
    assert state == "dropped" and err.startswith("held_for_coo:money_word:")
    assert len(letters) == 1 and text in letters[0]["reason"]


def test_escalation_is_held(tmp_path, monkeypatch):
    res, states, letters = _run(tmp_path, monkeypatch,
                                {"action": "escalate", "bubbles": ["ขอเช็คให้ก่อนนะครับ"], "reason": "needs CEO"})
    (state, err), = states
    assert state == "dropped" and err == "held_for_coo:escalation"
    assert len(letters) == 1  # the escalation letter only, no second HELD letter
