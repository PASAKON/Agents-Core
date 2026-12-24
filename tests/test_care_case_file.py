"""An escalation hands the COO a folder it can read: the chat with times and senders, and the pictures (O-20261225-0023-6be5)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lib.care import case_file
from tools import care_outbox, care_runner

T0 = datetime(2026, 12, 24, 16, 0, tzinfo=timezone.utc)


def _escalate(tmp_path, monkeypatch, **patch):
    letters = []
    monkeypatch.setattr(care_outbox, "notify_coo_escalation", lambda **kw: letters.append(kw) or True)
    shot = tmp_path / "shot.PNG"
    shot.write_bytes(b"picture")
    thread = [{"direction": "in", "text": "ช่วยเช็กพอร์ตครับ", "time": "10:00"}]
    row = {"id": 1, "sender_id": "Usynth", "display_name": "Synth", "status": "ready", "message_type": "text",
           "payload": {"text": "ช่วยเช็กพอร์ตครับ"}, "created_at": (T0 - timedelta(seconds=100)).isoformat(), "oa_messages": thread}
    care_runner.run_hourly_batch(
        db_path=tmp_path / "care.db", account_slug="black_liquidity", live_send=False, force_outside_hours=True,
        fetch_ready_fn=lambda **k: {"ok": True, "rows": [row]},
        turn_fn=lambda **kw: {"action": "escalate", "bubbles": ["รับเรื่องแล้วครับ"], "reason": "check"},
        screenshot_fn=lambda *a, **k: str(shot),
        mark_done_fn=lambda ids: None, drain_fn=lambda **k: {"ok": True}, clock_fn=lambda: T0)
    return letters


def test_the_letter_points_at_a_case_file_with_chat_and_picture(tmp_path, monkeypatch):
    letters = _escalate(tmp_path, monkeypatch)
    case = Path(letters[0]["case_file"])
    assert case.is_relative_to(tmp_path)  # a test or shadow run never writes to the live folder
    data = json.loads(case.read_text(encoding="utf-8"))
    first = data["messages"][0]
    assert first["sender_id"] == "Usynth" and first["at"] and first["text"] == "ช่วยเช็กพอร์ตครับ"
    assert any(m["from"] == "us" for m in data["messages"])
    assert data["chat_on_screen"][0]["time"] == "10:00"
    assert [(case.parent / m).read_bytes() for m in data["media"]] == [b"picture"]
    assert stat.S_IMODE(case.stat().st_mode) == 0o640 and stat.S_IMODE(case.parent.stat().st_mode) == 0o750


def test_a_failing_case_file_never_stops_the_letter(tmp_path, monkeypatch):
    monkeypatch.setattr(case_file, "write", lambda *a, **k: 1 / 0)
    letters = _escalate(tmp_path, monkeypatch)
    assert len(letters) == 1 and "case_file" not in letters[0]


def test_old_cases_go_and_links_and_other_customers_stay_out(tmp_path):
    conn = sqlite3.connect(tmp_path / "c.db")
    conn.executescript("CREATE TABLE care_queue(customer_id,text,media,received_at);"
                       "CREATE TABLE care_outbox(recipient_id,payload_json,state,sent_at,created_at);"
                       "INSERT INTO care_queue VALUES('A','a','[]','1'),('B','b','[]','2');")
    root = tmp_path / "cases"
    old = root / "old"
    old.mkdir(parents=True)
    os.utime(old, (1, 1))
    link = tmp_path / "link.png"
    link.symlink_to(tmp_path / "c.db")
    kw = dict(customer_id="A", display_name="A", account_slug="mooniex", round_id="r", reason="x", root=root)
    case = case_file.write(conn, media=[str(link), str(tmp_path / "gone.png"), ""], **kw)
    data = json.loads(case.read_text())
    assert [m["text"] for m in data["messages"]] == ["a"] and data["media"] == []
    assert not old.exists()


def test_the_letter_text_names_the_file(monkeypatch):
    sent = []
    monkeypatch.setattr(care_outbox, "_letter_to_coo", lambda subj, body, *a: sent.append(body) or True)
    care_outbox.notify_coo_escalation(customer_id="U", display_name="T", round_id="r", reason="x", case_file="/c/case.json")
    assert "/c/case.json" in sent[0]
