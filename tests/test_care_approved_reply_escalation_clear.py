"""Tests for auto-resolving pending `care_escalations` rows after an approved OA reply is SENT."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from tools import care_approved_reply as car


class _FakePage:
    def locator(self, _sel: str):
        return self

    first = property(lambda self: self)

    def fill(self, _text: str) -> None:
        pass

    def inner_text(self) -> str:
        return "BLACK LIQUIDITY"


def _patch_oa(monkeypatch: pytest.MonkeyPatch, db_path: Path, *, use_runtime_attr: bool, send_outcome: str | Exception) -> None:
    from lib.care import channels
    from tools import care_inbox

    if use_runtime_attr:
        pf = SimpleNamespace(
            oa_chat_url="https://chat.line.biz/test",
            channel_display_name="BLACK LIQUIDITY",
            runtime_db_path=db_path,
        )
    else:
        pf = SimpleNamespace(
            oa_chat_url="https://chat.line.biz/test",
            channel_display_name="BLACK LIQUIDITY",
            default_db_path=db_path,
        )
    monkeypatch.setattr(channels, "get_channel_profile", lambda _acct: pf)

    @contextmanager
    def _fake_open(_pf, purpose="", wait_s=0):
        yield _FakePage(), True

    monkeypatch.setattr(care_inbox, "_open_or_reuse_oa_page", _fake_open)
    monkeypatch.setattr(care_inbox, "_goto_signed_in", lambda _page, _url: None)

    def _fake_send(_page, _name, _after, _texts, *, check, before_send):
        if isinstance(send_outcome, Exception):
            raise send_outcome
        if not check:
            before_send()
        return send_outcome

    monkeypatch.setattr(car, "send_oa", _fake_send)


def _init_prod_like_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.executescript(
            """
            CREATE TABLE care_escalations (
                round_id TEXT NOT NULL,
                customer_id TEXT NOT NULL,
                reason TEXT NOT NULL,
                destination TEXT NOT NULL DEFAULT 'coo',
                state TEXT NOT NULL DEFAULT 'pending',
                PRIMARY KEY(round_id, customer_id)
            );
            CREATE TABLE care_followups (
                customer_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL
            );
            CREATE TABLE care_queue (
                event_id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                display_name TEXT NOT NULL
            );
            CREATE TABLE care_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient_id TEXT NOT NULL,
                recipient_display_name TEXT NOT NULL
            );
            INSERT INTO care_followups (customer_id, display_name) VALUES
                ('U_synth_fu', 'ลูกค้า ทดสอบ'),
                ('U_synth_other', 'คนอื่น ไม่เกี่ยว');
            INSERT INTO care_queue (event_id, customer_id, display_name) VALUES
                ('ev1', 'U_synth_q', 'ลูกค้า  ทดสอบ');
            INSERT INTO care_outbox (recipient_id, recipient_display_name) VALUES
                ('U_synth_ob', 'ลูกค้า ทดสอบ');
            INSERT INTO care_escalations (round_id, customer_id, reason, state) VALUES
                ('r1', 'U_synth_fu', 'unknown question', 'pending'),
                ('r2', 'U_synth_q', 'needs check', 'pending'),
                ('r3', 'U_synth_ob', 'manual reply', 'pending'),
                ('r4', 'U_synth_other', 'other pending', 'pending'),
                ('r5', 'U_synth_fu', 'already done', 'resolved');
            """
        )
    conn.close()


def test_run_oa_sent_resolves_pending_escalations_via_lookup_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "care_bl_runtime.db"
    _init_prod_like_db(db_path)
    _patch_oa(monkeypatch, db_path, use_runtime_attr=False, send_outcome="SENT 2 of 2")

    a = car.parse(
        [
            "send",
            "oa",
            "--account=black_liquidity",
            "--name=ลูกค้า ทดสอบ",
            "--after=สวัสดีครับ",
            "--text=ตอบเรียบร้อยครับ",
        ]
    )
    out = car.run_oa(a, tmp_path / "state")
    assert out == "SENT 2 of 2"

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT round_id, state FROM care_escalations ORDER BY round_id").fetchall()
    conn.close()
    assert rows == [
        ("r1", "resolved"),
        ("r2", "resolved"),
        ("r3", "resolved"),
        ("r4", "pending"),
        ("r5", "resolved"),
    ]


def test_run_oa_sent_resolves_direct_name_status_schema_and_timestamps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "care_direct.db"
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.executescript(
            """
            CREATE TABLE care_escalations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id TEXT,
                customer_name TEXT,
                status TEXT NOT NULL,
                resolved_at TEXT,
                updated_at TEXT
            );
            CREATE TABLE care_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_id TEXT NOT NULL,
                display_name TEXT NOT NULL
            );
            INSERT INTO care_messages (customer_id, display_name) VALUES ('U_msg_1', 'เคส เมสเสจ');
            INSERT INTO care_escalations (customer_id, customer_name, status) VALUES
                ('U_direct_1', 'เคส เมสเสจ', 'pending'),
                ('U_msg_1', NULL, 'pending'),
                ('U_keep_1', 'คนอื่น', 'pending');
            """
        )
    conn.close()

    _patch_oa(monkeypatch, db_path, use_runtime_attr=True, send_outcome="SENT 1 of 1")
    a = car.parse(
        [
            "send",
            "oa",
            "--account=black_liquidity",
            "--name=เคส เมสเสจ",
            "--after=ครับ",
            "--text=แจ้งแล้วครับ",
        ]
    )
    assert car.run_oa(a, tmp_path / "state") == "SENT 1 of 1"

    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        "SELECT id, status, resolved_at IS NOT NULL, updated_at IS NOT NULL FROM care_escalations ORDER BY id"
    ).fetchall()
    conn.close()
    assert rows == [
        (1, "resolved", 1, 1),
        (2, "resolved", 1, 1),
        (3, "pending", 0, 0),
    ]


def test_run_oa_check_leaves_pending_escalations_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "care_bl_runtime.db"
    _init_prod_like_db(db_path)
    _patch_oa(monkeypatch, db_path, use_runtime_attr=False, send_outcome="READY, nothing sent")

    a = car.parse(
        [
            "send",
            "oa",
            "--account=black_liquidity",
            "--name=ลูกค้า ทดสอบ",
            "--after=สวัสดีครับ",
            "--text=ตอบเรียบร้อยครับ",
            "--check",
        ]
    )
    assert car.run_oa(a, tmp_path / "state") == "READY, nothing sent"

    conn = sqlite3.connect(str(db_path))
    pending = conn.execute("SELECT COUNT(*) FROM care_escalations WHERE state='pending'").fetchone()[0]
    conn.close()
    assert pending == 4


def test_run_oa_stop_failure_leaves_pending_escalations_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "care_bl_runtime.db"
    _init_prod_like_db(db_path)
    _patch_oa(monkeypatch, db_path, use_runtime_attr=False, send_outcome=car.Stop("bubble 1 UNCONFIRMED, do not resend"))

    a = car.parse(
        [
            "send",
            "oa",
            "--account=black_liquidity",
            "--name=ลูกค้า ทดสอบ",
            "--after=สวัสดีครับ",
            "--text=ตอบเรียบร้อยครับ",
        ]
    )
    with pytest.raises(car.Stop, match="UNCONFIRMED"):
        car.run_oa(a, tmp_path / "state")

    conn = sqlite3.connect(str(db_path))
    pending = conn.execute("SELECT COUNT(*) FROM care_escalations WHERE state='pending'").fetchone()[0]
    conn.close()
    assert pending == 4


def test_resolve_helper_handles_missing_db_and_missing_table(tmp_path: Path) -> None:
    assert car._resolve_pending_oa_escalations(tmp_path / "nope.db", "ใครก็ได้") == 0
    empty_db = tmp_path / "empty.db"
    sqlite3.connect(str(empty_db)).close()
    assert car._resolve_pending_oa_escalations(empty_db, "ใครก็ได้") == 0
