"""Offline privacy-guard tests: OA room-only read + foreign account-number send block.

Fake data only. Zero network calls, zero live browser connections.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from lib.care.browser_sender import BrowserSender, BrowserSenderConfig, PageSnapshot
from lib.care.outbox import Outbox, extract_account_numbers, find_foreign_account_numbers
from lib.care.quota import QuotaConfig
from lib.care.sender import CareSender
from tools import care_inbox


def _make_outbox_with_queue(tmp_path) -> tuple[sqlite3.Connection, Outbox]:
    conn = sqlite3.connect(":memory:")
    outbox = Outbox(conn)
    outbox.init_schema()
    conn.execute(
        "CREATE TABLE care_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT, text TEXT)"
    )
    conn.commit()
    return conn, outbox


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


def test_extract_and_find_foreign_account_numbers(tmp_path) -> None:
    conn, outbox = _make_outbox_with_queue(tmp_path)
    conn.execute("INSERT INTO care_queue(customer_id, text) VALUES (?, ?)", ("U_CUST_A", "my mt5 11112222"))
    conn.execute("INSERT INTO care_queue(customer_id, text) VALUES (?, ?)", ("U_CUST_B", "my mt5 99998888"))
    conn.commit()

    # URLs with digits are ignored.
    assert extract_account_numbers("https://clicks.pipaffiliates.com/c?c=1371560&l=th&p=1") == set()

    # Own number + published partner number are allowed.
    row_ok = {
        "recipient_id": "U_CUST_A",
        "payload_json": json.dumps([
            {"type": "text", "text": "checked 11112222, partner 1076642734510546315"}
        ]),
    }
    assert find_foreign_account_numbers(row_ok, conn) == []

    # Another customer's number is blocked.
    row_bad = {
        "recipient_id": "U_CUST_A",
        "payload_json": json.dumps([{"type": "text", "text": "account 99998888"}]),
    }
    assert find_foreign_account_numbers(row_bad, conn) == ["99998888"]
    conn.close()


def test_browser_sender_blocks_foreign_account_number(tmp_path) -> None:
    conn, outbox = _make_outbox_with_queue(tmp_path)
    conn.execute("INSERT INTO care_queue(customer_id, text) VALUES (?, ?)", ("U_CUST_A", "mt5 11112222"))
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


def test_care_sender_blocks_foreign_account_on_reply_and_push(tmp_path) -> None:
    conn, outbox = _make_outbox_with_queue(tmp_path)
    conn.execute("INSERT INTO care_queue(customer_id, text) VALUES (?, ?)", ("U_CUST_A", "mt5 11112222"))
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
