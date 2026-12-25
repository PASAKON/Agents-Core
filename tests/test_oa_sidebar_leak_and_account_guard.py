"""Offline privacy-guard tests: OA room-only read + 4-branch foreign account-number guard.

Fake data only. Zero network calls, zero live browser connections.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from lib.care.browser_sender import BrowserSender, BrowserSenderConfig, PageSnapshot
from lib.care.outbox import Outbox, extract_account_numbers, find_foreign_account_numbers
from lib.care.quota import QuotaConfig
from lib.care.sender import CareSender
from tools import care_inbox


def _init_care_db(conn: sqlite3.Connection) -> Outbox:
    outbox = Outbox(conn)
    outbox.init_schema()
    conn.execute(
        "CREATE TABLE care_queue ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT, text TEXT, media TEXT DEFAULT '[]', received_at TEXT DEFAULT '')"
    )
    conn.execute(
        "CREATE TABLE care_escalations ("
        "round_id TEXT, customer_id TEXT, reason TEXT, state TEXT DEFAULT 'pending')"
    )
    conn.commit()
    return outbox


def _make_outbox_with_queue() -> tuple[sqlite3.Connection, Outbox]:
    conn = sqlite3.connect(":memory:")
    return conn, _init_care_db(conn)


class _FakePage:
    def __init__(self, *, has_room: bool, bubbles: list[dict[str, Any]] | None):
        self.url = "https://chat.line.biz/U99c5594629de944663aedf8a57396c14/chat/Uaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.has_room = has_room
        self.bubbles = bubbles
        self.eval_calls: list[str] = []

    def wait_for_timeout(self, _ms: int) -> None:
        return None

    def locator(self, _sel: str):
        class _Loc:
            def inner_text(self_inner) -> str:
                return "BLACK LIQUIDITY"

        return _Loc()

    def evaluate(self, script: str, *_args: Any) -> Any:
        self.eval_calls.append(script)
        if "#content-secondary h4" in script:
            return "Fake Customer"
        if "!!document.querySelector('#content-secondary')" in script:
            return self.has_room
        if "querySelectorAll('.chat-body')" in script:
            assert "document.body" not in script
            assert "main.innerText" not in script
            return self.bubbles
        raise AssertionError(f"unexpected evaluate: {script[:80]}")


def _patch_open_page(monkeypatch: pytest.MonkeyPatch, page: _FakePage) -> None:
    @contextmanager
    def _fake_ctx(*_a: Any, **_kw: Any):
        yield (page, True)

    monkeypatch.setattr(care_inbox, "_open_or_reuse_oa_page", _fake_ctx)
    import lib.care.browser_sender as bs_mod

    monkeypatch.setattr(bs_mod, "open_chat", lambda *_a, **_kw: "id")


def test_read_oa_chat_refuses_when_room_container_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _FakePage(has_room=False, bubbles=[])
    _patch_open_page(monkeypatch, page)
    res = care_inbox.read_oa_chat_local("Fake Customer", account_slug="black_liquidity")
    assert res == {"ok": False, "error": "oa_room_container_missing"}


def test_read_oa_chat_refuses_when_room_bubbles_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _FakePage(has_room=True, bubbles=[])
    _patch_open_page(monkeypatch, page)
    res = care_inbox.read_oa_chat_local("Fake Customer", account_slug="black_liquidity")
    assert res == {"ok": False, "error": "oa_room_bubbles_unreadable"}


def test_read_oa_chat_uses_only_room_bubbles(monkeypatch: pytest.MonkeyPatch) -> None:
    bubbles = [
        {"direction": "in", "msg_id": "m1", "kind": "text", "text": "hello 11112222", "time": "10:00"},
    ]
    page = _FakePage(has_room=True, bubbles=bubbles)
    _patch_open_page(monkeypatch, page)
    res = care_inbox.read_oa_chat_local("Fake Customer", account_slug="black_liquidity")
    assert res["ok"] is True
    assert res["text"] == "hello 11112222"
    assert not any("document.body" in s or "main.innerText" in s for s in page.eval_calls)


def test_account_guard_rules_a_b_c_d_and_row64_shape(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    conn, _outbox = _make_outbox_with_queue()
    # Rule (a) + row 64 shape: Customer B's polluted queue text contains 99998888,
    # but Customer A sent 99998888 FIRST at 10:00Z (before B's 12:00Z scrape).
    conn.execute(
        "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?, ?, '[]', ?)",
        ("U_CUST_A", "my mt5 99998888", "2026-12-19T10:00:00+00:00"),
    )
    conn.execute(
        "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?, ?, '[]', ?)",
        ("U_CUST_B", "sidebar leak 99998888", "2026-12-19T12:00:00+00:00"),
    )
    # Rule (b): Customer C sent their own number 11112222 in text.
    conn.execute(
        "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?, ?, '[]', ?)",
        ("U_CUST_C", "mt5 11112222", "2026-12-19T11:00:00+00:00"),
    )
    # Rule (c): Customer D sent a picture before the reply (number only in picture, not text).
    conn.execute(
        "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?, ?, ?, ?)",
        ("U_CUST_D", "", '["/tmp/fake.png"]', "2026-12-19T11:30:00+00:00"),
    )
    # Rule (b) escalation fallback: Customer E has 33334444 in earlier care_escalations.
    conn.execute(
        "INSERT INTO care_escalations(round_id, customer_id, reason) VALUES (?, ?, ?)",
        ("r1", "U_CUST_E", "account_check:exness:33334444"),
    )
    conn.commit()

    # URLs with digits are ignored.
    assert extract_account_numbers("https://clicks.pipaffiliates.com/c?c=1371560&l=th&p=1") == set()

    # (a) row 64 shape: BLOCKED even though 99998888 appears in U_CUST_B's care_queue.text
    row_64 = {
        "recipient_id": "U_CUST_B",
        "created_at": "2026-12-19T12:05:00+00:00",
        "payload_json": json.dumps([{"type": "text", "text": "checking 99998888"}]),
    }
    assert find_foreign_account_numbers(row_64, conn, other_db_paths=[]) == ["99998888"]

    # (a) cross-DB: number first seen in sibling LINE DB is also BLOCKED
    sib_db = tmp_path / "sibling.db"
    sconn = sqlite3.connect(sib_db)
    _init_care_db(sconn)
    sconn.execute(
        "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?, ?, '[]', ?)",
        ("U_OTHER_DB", "my acct 66667777", "2026-12-18T09:00:00+00:00"),
    )
    sconn.commit()
    sconn.close()
    row_cross = {
        "recipient_id": "U_CUST_D",
        "created_at": "2026-12-19T12:00:00+00:00",
        "payload_json": json.dumps([{"type": "text", "text": "acct 66667777"}]),
    }
    assert find_foreign_account_numbers(row_cross, conn, other_db_paths=[sib_db]) == ["66667777"]

    # (b) own text + published partner number: ALLOWED
    row_own_txt = {
        "recipient_id": "U_CUST_C",
        "created_at": "2026-12-19T12:00:00+00:00",
        "payload_json": json.dumps([{"type": "text", "text": "checked 11112222, partner 1076642734510546315"}]),
    }
    assert find_foreign_account_numbers(row_own_txt, conn, other_db_paths=[sib_db]) == []

    # (b) own earlier care_escalations: ALLOWED
    row_own_esc = {
        "recipient_id": "U_CUST_E",
        "created_at": "2026-12-19T12:00:00+00:00",
        "payload_json": json.dumps([{"type": "text", "text": "checked 33334444"}]),
    }
    assert find_foreign_account_numbers(row_own_esc, conn, other_db_paths=[sib_db]) == []

    # (c) picture sent before reply, number not seen elsewhere: ALLOWED
    row_pic = {
        "recipient_id": "U_CUST_D",
        "created_at": "2026-12-19T12:00:00+00:00",
        "payload_json": json.dumps([{"type": "text", "text": "from your image 55556666"}]),
    }
    assert find_foreign_account_numbers(row_pic, conn, other_db_paths=[sib_db]) == []

    # (d) unknown number, no picture: BLOCKED
    row_unknown = {
        "recipient_id": "U_CUST_C",
        "created_at": "2026-12-19T12:00:00+00:00",
        "payload_json": json.dumps([{"type": "text", "text": "acct 77778888"}]),
    }
    assert find_foreign_account_numbers(row_unknown, conn, other_db_paths=[sib_db]) == ["77778888"]

    # Unreadable sibling DB: logs a warning and STILL enforces rule on conn
    missing = tmp_path / "does-not-exist.db"
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert find_foreign_account_numbers(row_64, conn, other_db_paths=[missing]) == ["99998888"]
    assert any("could not open sibling db" in rec.message for rec in caplog.records)
    conn.close()


def test_browser_sender_blocks_foreign_account_number() -> None:
    conn, outbox = _make_outbox_with_queue()
    conn.execute(
        "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?, ?, '[]', ?)",
        ("U_CUST_A", "mt5 11112222", "2026-12-19T10:00:00+00:00"),
    )
    conn.commit()
    rid, _ = outbox.enqueue(
        idempotency_key="k-foreign-bs",
        recipient_id="U_CUST_A",
        recipient_display_name="Fake A",
        message_kind="care_reply",
        payload=[{"type": "text", "text": "checking 99998888"}],
        channel_basic_id="@484hmkqs",
    )
    alerts: list[str] = []

    class _NeverTouchDriver:
        def get_page(self) -> PageSnapshot:
            raise AssertionError("driver must not be touched")

    cfg = BrowserSenderConfig(
        channel_basic_id="@484hmkqs",
        channel_display_name="BLACK LIQUIDITY",
        channel_name="@black_liquidity",
        enabled=True,
    )
    bs = BrowserSender(outbox, _NeverTouchDriver(), cfg=cfg, alert_coo=alerts.append, dry_run=False, winbox_only=True)
    assert bs.process(rid) == "blocked_foreign_account_number"
    assert outbox.get(rid)["state"] == "failed"
    assert outbox.get(rid)["last_error"] == "blocked_foreign_account_number"
    assert len(alerts) == 1
    assert "99998888" not in alerts[0]
    assert "Fake A" not in alerts[0]
    conn.close()


def test_care_sender_blocks_foreign_account_on_reply_and_push() -> None:
    conn, outbox = _make_outbox_with_queue()
    conn.execute(
        "INSERT INTO care_queue(customer_id, text, media, received_at) VALUES (?, ?, '[]', ?)",
        ("U_CUST_A", "mt5 11112222", "2026-12-19T10:00:00+00:00"),
    )
    conn.commit()
    now = datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc)
    rid_reply, _ = outbox.enqueue(
        idempotency_key="k-foreign-reply",
        recipient_id="U_CUST_A",
        recipient_display_name="Fake A",
        message_kind="care_reply",
        payload=[{"type": "text", "text": "checking 99998888"}],
        reply_token="tok-1",
        reply_token_expires_at=now + timedelta(minutes=5),
    )
    rid_push, _ = outbox.enqueue(
        idempotency_key="k-foreign-push",
        recipient_id="U_CUST_A",
        recipient_display_name="Fake A",
        message_kind="important_announcement",
        payload=[{"type": "text", "text": "notice 99998888"}],
    )
    alerts: list[str] = []

    def _never_http(*_a: Any, **_kw: Any):
        raise AssertionError("http must not be called")

    sender = CareSender(
        outbox,
        _never_http,
        "dummy-token",
        QuotaConfig(channel_id="ch"),
        alert_coo=alerts.append,
        dry_run=False,
        clock=lambda: now,
    )
    assert sender.process(rid_reply) == "blocked_foreign_account_number"
    assert sender.process(rid_push) == "blocked_foreign_account_number"
    assert outbox.get(rid_reply)["state"] == "failed"
    assert outbox.get(rid_push)["state"] == "failed"
    assert len(alerts) == 2
    assert all("99998888" not in a and "Fake A" not in a for a in alerts)
    conn.close()
