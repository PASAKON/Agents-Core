"""Unit tests for `tools/sompong_agy_fallback.py` (SomPong Primary -> Mac AGY COO Fallback)."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import sompong_agy_fallback as fb  # noqa: E402


def _make_inbox_db(db_path: Path, rows: list[tuple]) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """CREATE TABLE events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            platform TEXT NOT NULL,
            chat_type TEXT NOT NULL,
            target TEXT NOT NULL,
            sender_id TEXT NOT NULL,
            sender_name TEXT NOT NULL,
            role TEXT NOT NULL,
            message_id TEXT NOT NULL,
            quoted_message_id TEXT,
            reply_token TEXT,
            text TEXT NOT NULL,
            media TEXT NOT NULL DEFAULT '[]',
            ts INTEGER NOT NULL,
            received_at REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'delivered'
        )"""
    )
    conn.executemany(
        "INSERT INTO events(event_id, platform, chat_type, target, sender_id, sender_name, role, message_id, text, media, ts, received_at, state) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()


def test_primary_healthy_waits_75s_before_fallback_and_ignores_answered(tmp_path):
    db_file = tmp_path / "inbox.db"
    st_file = tmp_path / "state.json"
    now = 1_800_000_000.0
    _make_inbox_db(
        db_file,
        [
            ("tg-100", "telegram", "dm", "1521", "1521", "PASAKON", "ceo", "1", "เพิ่งส่งมา 10 วิ", "[]", int(now - 10), now - 10.0, "delivered"),
            ("tg-101", "telegram", "dm", "1521", "1521", "PASAKON", "ceo", "2", "ตอบไปแล้ว", "[]", int(now - 200), now - 200.0, "answered"),
        ],
    )
    sent = []
    res = fb.run_once(
        db_path=db_file,
        state_path=st_file,
        now=now,
        primary_fn=lambda: {"in_fallback": False, "reason": "primary_healthy"},
        send_fn=lambda box, msg, **kw: sent.append((box, msg, kw)) or {"ok": True},
    )
    assert res["relayed_count"] == 0
    assert sent == []

    res2 = fb.run_once(
        db_path=db_file,
        state_path=st_file,
        now=now + 80.0,
        primary_fn=lambda: {"in_fallback": False, "reason": "primary_healthy"},
        send_fn=lambda box, msg, **kw: sent.append((box, msg, kw)) or {"ok": True},
    )
    assert res2["relayed_count"] == 1
    assert res2["relayed_event_ids"] == ["tg-100"]
    assert sent[0][0] == fb.DEFAULT_MAC_COO_BOX
    assert 'event_id="tg-100"' in sent[0][1]


def test_quota_limit_triggers_immediate_fallback_and_deduplicates(tmp_path):
    db_file = tmp_path / "inbox.db"
    st_file = tmp_path / "state.json"
    now = 1_800_000_000.0
    _make_inbox_db(
        db_file,
        [
            ("tg-201", "telegram", "dm", "1521", "1521", "PASAKON", "ceo", "10", "เทสต์ fallback ทันที", "[]", int(now - 8), now - 8.0, "delivered"),
        ],
    )

    def fake_cmd(cmd):
        if cmd[:2] == ["tmux", "has-session"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return subprocess.CompletedProcess(cmd, 0, "You've hit your weekly limit · resets Dec 1, 11am\n", "")

    prim = fb.check_primary_claude_coo(run_cmd=fake_cmd)
    assert prim["in_fallback"] is True
    assert "hit your weekly limit" in prim["reason"]

    sent = []
    res1 = fb.run_once(
        db_path=db_file,
        state_path=st_file,
        now=now,
        primary_fn=lambda: prim,
        send_fn=lambda box, msg, **kw: sent.append((box, msg)) or {"ok": True},
    )
    assert res1["relayed_count"] == 1
    assert len(sent) == 1

    res2 = fb.run_once(
        db_path=db_file,
        state_path=st_file,
        now=now + 5.0,
        primary_fn=lambda: prim,
        send_fn=lambda box, msg, **kw: sent.append((box, msg)) or {"ok": True},
    )
    assert res2["relayed_count"] == 0
    assert len(sent) == 1



def test_buffering_queued_rows_wait_in_sompong_inbox_before_mac_agy_wake(tmp_path):
    db_file = tmp_path / "inbox.db"
    st_file = tmp_path / "state.json"
    now = 1_800_000_000.0
    _make_inbox_db(
        db_file,
        [
            # Still inside Adaptive Sliding Buffer (state='queued') -> must NOT wake Mac AGY yet!
            ("tg-301", "telegram", "dm", "1521", "1521", "PASAKON", "ceo", "11", "ข้อความที่ 1 กำลังพิมพ์ต่อ", "[]", int(now - 30), now - 30.0, "queued"),
        ],
    )
    sent = []
    res = fb.run_once(
        db_path=db_file,
        state_path=st_file,
        now=now,
        primary_fn=lambda: {"in_fallback": True, "reason": "claude_coo_blocked:hit your weekly limit"},
        send_fn=lambda box, msg, **kw: sent.append((box, msg)) or {"ok": True},
    )
    assert res["relayed_count"] == 0
    assert sent == []



def test_orphan_queued_rows_past_190s_rescued_if_inbox_flusher_stalls(tmp_path):
    db_file = tmp_path / "inbox.db"
    st_file = tmp_path / "state.json"
    now = 1_800_000_000.0
    _make_inbox_db(
        db_file,
        [
            ("tg-302", "telegram", "dm", "1521", "1521", "PASAKON", "ceo", "12", "ค้าง queued เกิน 190 วิ", "[]", int(now - 200), now - 200.0, "queued"),
        ],
    )
    sent = []
    res = fb.run_once(
        db_path=db_file,
        state_path=st_file,
        now=now,
        primary_fn=lambda: {"in_fallback": True, "reason": "tmux_session_missing"},
        send_fn=lambda box, msg, **kw: sent.append((box, msg)) or {"ok": True},
    )
    assert res["relayed_count"] == 1
    assert res["relayed_event_ids"] == ["tg-302"]


def test_append_fallback_log_writes_one_line(tmp_path):
    from tools import sompong_agy_fallback as fb

    log = tmp_path / "work" / "fallback-log.md"
    fb.append_fallback_log(log, now=1764604800.0, event="2 unanswered (e1, e2)", did="relayed to coo-agy", open_items="2 unanswered")
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("- 2025-12-01 23:00 TH | 2 unanswered (e1, e2) | relayed to coo-agy | open: 2 unanswered")
