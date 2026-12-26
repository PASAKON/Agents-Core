"""Offline tests for LINE Unknown / blocked customer (`customer_unreachable`) handling."""
from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from lib.care.browser_sender import (
    CUSTOMER_UNREACHABLE_NOTICE,
    CUSTOMER_UNREACHABLE_REASON,
    BrowserSender,
    BrowserSenderConfig,
    PageSnapshot,
    inspect_oa_dom,
)
from lib.care.outbox import Outbox
from tools import care_approved_reply


def test_inspect_oa_dom_detects_customer_unreachable() -> None:
    html = f"<div id='content-secondary'><h4>Unknown</h4><p>{CUSTOMER_UNREACHABLE_NOTICE}</p></div>"
    insp = inspect_oa_dom(html, "https://chat.line.biz/U99c5594629de944663aedf8a57396c14/chat/U0")
    assert insp.page_state == CUSTOMER_UNREACHABLE_REASON
    assert insp.hazard_detail == CUSTOMER_UNREACHABLE_REASON


def test_browser_sender_drops_unreachable_without_alerting_human() -> None:
    conn = sqlite3.connect(":memory:")
    outbox = Outbox(conn)
    outbox.init_schema()
    rid, _ = outbox.enqueue(
        idempotency_key="k-unreachable",
        recipient_id="U_BLOCKED",
        recipient_display_name="Unknown",
        message_kind="care_reply",
        payload=[{"type": "text", "text": "hello"}],
        channel_basic_id="@484hmkqs",
    )
    alerts: list[str] = []

    normal_html = (
        __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "care_dom" / "normal_chat.html"
    ).read_text(encoding="utf-8")

    class _BlockedDriver:
        def get_page(self) -> PageSnapshot:
            return PageSnapshot(
                html=normal_html,
                url="https://chat.line.biz/U99c5594629de944663aedf8a57396c14/chat/U_BLOCKED",
            )

        def select_thread(self, _cid: str) -> PageSnapshot:
            return PageSnapshot(
                html=f"<div id='content-secondary'><h4>Unknown</h4><p>{CUSTOMER_UNREACHABLE_NOTICE}</p></div>",
                url="https://chat.line.biz/bot/chat/U_BLOCKED",
            )

    cfg = BrowserSenderConfig(
        channel_basic_id="@484hmkqs",
        channel_display_name="BLACK LIQUIDITY",
        channel_name="@black_liquidity",
        enabled=True,
    )
    bs = BrowserSender(outbox, _BlockedDriver(), cfg=cfg, alert_coo=alerts.append, dry_run=False, winbox_only=True)
    assert bs.process(rid) == CUSTOMER_UNREACHABLE_REASON
    row = outbox.get(rid)
    assert row["state"] == "dropped"
    assert row["last_error"] == CUSTOMER_UNREACHABLE_REASON
    assert alerts == []
    conn.close()


def test_browser_sender_defers_when_stale_unknown_room_belongs_to_other_customer() -> None:
    conn = sqlite3.connect(":memory:")
    outbox = Outbox(conn)
    outbox.init_schema()
    rid, _ = outbox.enqueue(
        idempotency_key="k-stale-unknown",
        recipient_id="U_REAL",
        recipient_display_name="Real Customer",
        message_kind="care_reply",
        payload=[{"type": "text", "text": "hello"}],
        channel_basic_id="@484hmkqs",
    )
    alerts: list[str] = []
    normal_html = (
        __import__("pathlib").Path(__file__).resolve().parent / "fixtures" / "care_dom" / "normal_chat.html"
    ).read_text(encoding="utf-8")

    class _StaleDriver:
        def get_page(self) -> PageSnapshot:
            return PageSnapshot(
                html=normal_html,
                url="https://chat.line.biz/U99c5594629de944663aedf8a57396c14/chat/U_OTHER",
            )

        def select_thread(self, _cid: str) -> PageSnapshot:
            # Did not move: still showing U_OTHER's Unknown room.
            return PageSnapshot(
                html=f"<div id='content-secondary'><h4>Unknown</h4><p>{CUSTOMER_UNREACHABLE_NOTICE}</p></div>",
                url="https://chat.line.biz/bot/chat/U_OTHER",
            )

    cfg = BrowserSenderConfig(
        channel_basic_id="@484hmkqs",
        channel_display_name="BLACK LIQUIDITY",
        channel_name="@black_liquidity",
        enabled=True,
    )
    bs = BrowserSender(outbox, _StaleDriver(), cfg=cfg, alert_coo=alerts.append, dry_run=False, winbox_only=True)
    assert bs.process(rid) == "deferred_room_not_open"
    row = outbox.get(rid)
    assert row["state"] == "deferred"
    assert row["last_error"] == "room_not_open"
    assert alerts == []
    conn.close()


def test_care_approved_reply_reports_customer_unreachable() -> None:
    class _FakePage:
        def locator(self, _sel: str):
            class _Loc:
                first = property(lambda self: self)

                def fill(self, _v: str) -> None:
                    return None

                def nth(self, _i: int):
                    return self

                def click(self, **_kw: Any) -> None:
                    return None

            return _Loc()

        def wait_for_timeout(self, _ms: int) -> None:
            return None

        def evaluate(self, script: str, *_args: Any) -> Any:
            if ".list-group-item-chat" in script:
                return [0]
            if "#content-secondary" in script:
                return f"Unknown\n{CUSTOMER_UNREACHABLE_NOTICE}"
            return ""

    with pytest.raises(care_approved_reply.Stop, match="customer_unreachable"):
        care_approved_reply.send_oa(_FakePage(), "Gone User", "hi", ["reply"], check=False, before_send=lambda: None)
