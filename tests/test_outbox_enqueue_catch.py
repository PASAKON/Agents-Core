"""Per-site tests verifying every Outbox.enqueue() caller catches OutboundFactsBlockedError."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from pathlib import Path

import pytest

from lib.care import outbound_facts as obf
from lib.care.outbox import Outbox
from lib.care.pipeline import CareGate, CarePipeline
from tools import care_outbox, care_runner, lunar_goal_watchdog


def _block_enqueue(monkeypatch: pytest.MonkeyPatch, *, channel: str = "black_liquidity") -> None:
    def raise_blocked(self, *a, **kw):
        raise obf.OutboundFactsBlockedError(["unverified_url"], channel=channel, row_id=None)

    monkeypatch.setattr(Outbox, "enqueue", raise_blocked)


def _capture_cos(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    alerts: list[str] = []

    def fake_letter(subject: str, body: str, prio: str = "normal", recipient: str = "coo"):
        alerts.append(body)
        return True

    monkeypatch.setattr(care_outbox, "_letter_to_cos", fake_letter)
    return alerts


def test_care_runner_followup_catches_blocked_enqueue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    alerts = _capture_cos(monkeypatch)
    _block_enqueue(monkeypatch, channel="black_liquidity")

    db_path = tmp_path / "care_bl.db"
    conn, ob, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
    try:
        care_runner._ensure_auxiliary_tables(conn)
        conn.execute(
            "INSERT INTO care_followups (customer_id, display_name, followup_count, steps_sent, verified_done, is_rebate_hold, last_out_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("U_FU_1", "SECRET_NAME_1", 0, 1, 0, 0, (now - timedelta(hours=25)).isoformat(), now.isoformat()),
        )
        conn.commit()
    finally:
        conn.close()

    res = care_runner.run_line_oa_followup_batch(
        db_path=db_path,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        clock_fn=lambda: now,
        read_oa_fn=lambda *_a, **_kw: {"ok": True, "last_direction": "out", "messages": [{"direction": "out", "text": "ส่งขั้นตอนแล้วครับ"}]},
        drain_fn=lambda **kw: pytest.fail("drain must not run when enqueue blocked"),
    )
    assert res["ok"] is True
    assert res["followed_up_count"] == 0
    assert any(c.get("action") == "blocked_outbound_facts" for c in res["checked"])
    assert len(alerts) == 1
    assert "care_runner_followup" in alerts[0]
    assert "unverified_url" in alerts[0]
    assert "SECRET_NAME_1" not in alerts[0]

    # Verify followup_count stayed 0 and outbox is empty.
    conn2, _, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        cnt = conn2.execute("SELECT followup_count FROM care_followups WHERE customer_id='U_FU_1'").fetchone()[0]
        assert cnt == 0
        assert conn2.execute("SELECT COUNT(*) FROM care_outbox").fetchone()[0] == 0
    finally:
        conn2.close()


def test_lunar_goal_watchdog_catches_blocked_enqueue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    alerts = _capture_cos(monkeypatch)
    _block_enqueue(monkeypatch, channel="black_liquidity")

    drained = []
    monkeypatch.setattr(care_outbox, "drain_outbox_winbox", lambda **kw: drained.append(kw))
    care_dir = tmp_path / "care_dbs"
    care_dir.mkdir()
    db_path = care_dir / "care_bl_runtime.db"
    conn, _, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        care_runner._ensure_auxiliary_tables(conn)
    finally:
        conn.close()

    res = lunar_goal_watchdog._default_deliver_message(
        platform="line_oa",
        channel_slug="black_liquidity",
        platform_user_id="U_WD_1",
        display_name="SECRET_WD_NAME",
        text="เช็กสถานะให้ครับ",
        live_send=True,
        care_state_dir=care_dir,
        notify_coo_fn=lambda body: alerts.append(body) or True,
    )
    assert res["ok"] is False
    assert res["code"] == "outbound_facts_blocked"
    assert drained == []
    assert len(alerts) == 1
    assert "lunar_goal_watchdog" in alerts[0]
    assert "SECRET_WD_NAME" not in alerts[0]


def test_pipeline_inbound_ack_catches_blocked_enqueue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    alerts = _capture_cos(monkeypatch)
    _block_enqueue(monkeypatch, channel="mooniex")

    sent = []

    class FakeSender:
        dry_run = True

        def __init__(self, outbox):
            self.outbox = outbox

        def process(self, row_id: int) -> str:
            sent.append(row_id)
            return "sent"

    now = datetime(2026, 12, 27, 5, 0, tzinfo=timezone.utc)
    conn = sqlite3.connect(str(tmp_path / "pipe_ack.db"))
    ob = Outbox(conn)
    ob.init_schema()
    sender = FakeSender(ob)
    pipe = CarePipeline(ob, sender, quiet_hours=1, clock=lambda: now)
    pipe.init_schema()

    rid = pipe.ingest(
        event_id="ev-ack-1",
        customer_id="U_ACK_1",
        display_name="SECRET_ACK_NAME",
        text="สวัสดีครับ",
        media=[],
        reply_token="rtok-1",
    )
    assert rid is None
    assert sent == []
    assert conn.execute("SELECT COUNT(*) FROM care_acks").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM care_outbox").fetchone()[0] == 0
    assert len(alerts) == 1
    assert "pipeline_ack" in alerts[0]
    assert "SECRET_ACK_NAME" not in alerts[0]
    conn.close()


def test_pipeline_care_gate_catches_blocked_enqueue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    alerts = _capture_cos(monkeypatch)
    _block_enqueue(monkeypatch, channel="mooniex")

    class FakeSender:
        dry_run = True

        def __init__(self, outbox):
            self.outbox = outbox

        def process(self, row_id: int) -> str:
            return "sent"

    now = datetime(2026, 12, 27, 5, 0, tzinfo=timezone.utc)
    conn = sqlite3.connect(str(tmp_path / "pipe_gate.db"))
    ob = Outbox(conn)
    ob.init_schema()
    sender = FakeSender(ob)
    pipe = CarePipeline(ob, sender, quiet_hours=1, clock=lambda: now)
    pipe.init_schema()
    conn.execute(
        "INSERT INTO care_queue (event_id, customer_id, display_name, text, media, received_at, round_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("ev-g-1", "U_G_1", "SECRET_GATE_NAME", "สวัสดีครับ", "[]", now.isoformat(), "R1"),
    )
    conn.commit()

    gate = CareGate(pipe, "R1", "U_G_1")
    res = gate.call("reply", bubbles=["ลองดูที่เว็บอื่นครับ"])
    assert res["status"] == "escalate"
    assert res["outbox_id"] is None
    assert res["code"] == "outbound_facts_blocked"
    assert conn.execute("SELECT COUNT(*) FROM care_outbox").fetchone()[0] == 0
    esc = conn.execute("SELECT reason FROM care_escalations WHERE round_id='R1' AND customer_id='U_G_1'").fetchone()
    assert esc is not None and esc[0].startswith("outbound_facts_blocked:unverified_url")
    turn = conn.execute("SELECT action FROM care_turns WHERE round_id='R1' AND customer_id='U_G_1'").fetchone()
    assert turn == ("escalate",)
    assert len(alerts) == 1
    assert "pipeline_gate" in alerts[0]
    assert "SECRET_GATE_NAME" not in alerts[0]
    conn.close()


def test_care_outbox_operator_catches_blocked_enqueue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    alerts = _capture_cos(monkeypatch)
    _block_enqueue(monkeypatch, channel="mooniex")

    db_path = tmp_path / "op.db"
    conn, _, _ = care_outbox.open_runtime(db_path, account_slug="mooniex")
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS care_escalations (round_id TEXT, customer_id TEXT, reason TEXT, state TEXT DEFAULT 'pending')"
        )
        conn.execute(
            "INSERT INTO care_escalations (round_id, customer_id, reason, state) VALUES ('R1', 'U_OP_1', 'wait', 'pending')"
        )
        conn.commit()
    finally:
        conn.close()

    args = argparse.Namespace(
        db=str(db_path),
        account="mooniex",
        customer_id="U_OP_1",
        display_name="SECRET_OP_NAME",
        text=["ข้อความทดสอบ"],
        ceo_approved_amount=None,
        slip_image=None,
        idempotency_key="op-key-1",
    )
    rc = care_outbox.cmd_enqueue_operator(args)
    assert rc == 2
    err = json.loads(capsys.readouterr().err)
    assert err["ok"] is False and err["code"] == "outbound_facts_blocked"
    assert len(alerts) == 1
    assert "care_outbox_operator" in alerts[0]
    assert "SECRET_OP_NAME" not in alerts[0]

    # Escalation must remain pending (not wrongly resolved).
    conn2, _, _ = care_outbox.open_runtime(db_path, account_slug="mooniex")
    try:
        state = conn2.execute("SELECT state FROM care_escalations WHERE customer_id='U_OP_1'").fetchone()[0]
        assert state == "pending"
        assert conn2.execute("SELECT COUNT(*) FROM care_outbox").fetchone()[0] == 0
    finally:
        conn2.close()
