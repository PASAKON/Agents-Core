"""Tests for #174 Part 2: LINE unfollow/follow cursor, CRM events, follow-up stop/lift, counts.

All IDs and names are synthetic. No network or live databases are touched.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from pathlib import Path
from typing import Any

from lib.crm.central_crm import CentralCrmStore
from tools import care_counts, care_outbox, care_runner, lunar_goal_watchdog

SYNTH_LINE_A = "U000000000000000000000000000000aa"
SYNTH_LINE_B = "U000000000000000000000000000000bb"
SYNTH_LINE_UNK = "U000000000000000000000000000000ff"
T0 = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)


def _follow_mod():
    from lib.care import follow_events

    return follow_events


def _seed_crm_case(
    store: CentralCrmStore,
    *,
    platform: str = "line_oa",
    channel_slug: str = "black_liquidity",
    user_id: str = SYNTH_LINE_A,
    stage: str = "steps_sent",
    outcome_status: str = "in_progress",
    ts: datetime = T0,
) -> dict[str, Any]:
    return store.upsert_turn(
        {
            "ts": ts.isoformat().replace("+00:00", "Z"),
            "platform": platform,
            "channel_slug": channel_slug,
            "platform_user_id": user_id,
            "display_name": "Synth Trader",
            "actor": "lunar_agno",
            "action": "reply",
            "crm_patch": {"stage": stage, "outcome_status": outcome_status, "broker": "xm"},
        }
    )


def _crm_events_for_case(store: CentralCrmStore, case_id: int) -> list[dict[str, Any]]:
    conn = store._connect_sqlite()
    try:
        rows = conn.execute(
            "SELECT actor, event_type, summary, meta_json FROM crm_events WHERE case_id = ? ORDER BY event_id",
            (case_id,),
        ).fetchall()
        return [
            {
                "actor": r[0],
                "event_type": r[1],
                "summary": r[2],
                "meta": json.loads(r[3]),
            }
            for r in rows
        ]
    finally:
        conn.close()


def _seed_care_followup(
    db_path: Path,
    *,
    account_slug: str,
    customer_id: str,
    last_out_at: datetime,
    display_name: str = "Synth Trader",
) -> None:
    conn, _outbox, _ = care_outbox.open_runtime(db_path, account_slug=account_slug)
    try:
        care_runner._ensure_auxiliary_tables(conn)
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO care_followups "
                "(customer_id, display_name, followup_count, steps_sent, verified_done, is_rebate_hold, "
                "last_out_at, last_followup_at, updated_at) VALUES (?, ?, 0, 1, 0, 0, ?, '', ?)",
                (customer_id, display_name, last_out_at.isoformat(), last_out_at.isoformat()),
            )
    finally:
        conn.close()


def _make_fetch_stub(events: list[dict[str, Any]]):
    def _fetch(*, account_slug: str, after_id: int = 0, limit: int = 200, **_kw: Any) -> dict[str, Any]:
        rows = [
            ev
            for ev in sorted(events, key=lambda r: int(r["id"]))
            if ev["account_slug"] == account_slug and int(ev["id"]) > int(after_id)
        ][:limit]
        return {"ok": True, "rows": rows}

    return _fetch


def test_crm_events_recorded_on_open_case_only_and_no_user_id_or_fake_case(tmp_path: Path) -> None:
    fe = _follow_mod()
    crm = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    opened = _seed_crm_case(crm, platform="line_oa", channel_slug="black_liquidity", user_id=SYNTH_LINE_A)
    # Closed case for user B must NOT get a fake open case or event.
    closed = _seed_crm_case(
        crm,
        platform="line_oa",
        channel_slug="black_liquidity",
        user_id=SYNTH_LINE_B,
        stage="closed_lost",
        outcome_status="declined",
    )
    db_path = tmp_path / "care_bl_runtime.db"
    events = [
        {
            "id": 1,
            "account_slug": "black_liquidity",
            "line_user_id": SYNTH_LINE_A,
            "event_type": "unfollow",
            "event_at": (T0 + timedelta(hours=1)).isoformat(),
            "webhook_event_id": "wh-1",
        },
        {
            "id": 2,
            "account_slug": "black_liquidity",
            "line_user_id": SYNTH_LINE_UNK,
            "event_type": "unfollow",
            "event_at": (T0 + timedelta(hours=2)).isoformat(),
            "webhook_event_id": "wh-2",
        },
        {
            "id": 3,
            "account_slug": "black_liquidity",
            "line_user_id": SYNTH_LINE_B,
            "event_type": "unfollow",
            "event_at": (T0 + timedelta(hours=3)).isoformat(),
            "webhook_event_id": "wh-3",
        },
        {
            "id": 4,
            "account_slug": "black_liquidity",
            "line_user_id": SYNTH_LINE_A,
            "event_type": "follow",
            "event_at": (T0 + timedelta(hours=4)).isoformat(),
            "webhook_event_id": "wh-4",
        },
    ]
    conn, outbox, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        r1 = fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            crm_store=crm,
            fetch_fn=_make_fetch_stub(events),
        )
        assert r1["ok"] is True
        assert r1["processed"] == 4
        assert r1["cursor_after"] == 4

        # Restart / re-run with same events: cursor prevents repeating or skipping.
        r2 = fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            crm_store=crm,
            fetch_fn=_make_fetch_stub(events),
        )
        assert r2["processed"] == 0
        assert r2["cursor_after"] == 4
    finally:
        conn.close()

    evs_a = _crm_events_for_case(crm, opened["case_id"])
    assert [e["event_type"] for e in evs_a if e["event_type"].startswith("line_")] == [
        "line_unfollow",
        "line_follow",
    ]
    serialized = json.dumps(evs_a)
    assert SYNTH_LINE_A not in serialized
    assert SYNTH_LINE_UNK not in serialized

    evs_b = _crm_events_for_case(crm, closed["case_id"])
    assert [e["event_type"] for e in evs_b if e["event_type"].startswith("line_")] == []

    # Unknown user did NOT create a fake customer or case.
    sconn = crm._connect_sqlite()
    try:
        cnt_unk = sconn.execute(
            "SELECT COUNT(*) FROM crm_identities WHERE platform_user_id = ?", (SYNTH_LINE_UNK,)
        ).fetchone()[0]
        assert cnt_unk == 0
    finally:
        sconn.close()


def test_late_unfollow_does_not_cancel_after_newer_follow_or_message_and_sent_untouched(tmp_path: Path) -> None:
    fe = _follow_mod()
    db_path = tmp_path / "care_bl_runtime.db"
    conn, outbox, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        care_runner._ensure_auxiliary_tables(conn)
        sent_id, _ = outbox.enqueue(
            idempotency_key="sent-key-1",
            recipient_id=SYNTH_LINE_A,
            recipient_display_name="Synth Trader",
            message_kind="care_reply",
            payload=[{"type": "text", "text": "already sent"}],
            channel_basic_id="@484hmkqs",
        )
        fe.mark_followup_outbox(conn, sent_id)
        assert outbox.claim_sending(sent_id, "oa_browser")
        assert outbox.mark_sent(sent_id)

        queued_id, _ = outbox.enqueue(
            idempotency_key="queued-key-1",
            recipient_id=SYNTH_LINE_A,
            recipient_display_name="Synth Trader",
            message_kind="care_reply",
            payload=[{"type": "text", "text": "pending followup"}],
            channel_basic_id="@484hmkqs",
        )
        fe.mark_followup_outbox(conn, queued_id)

        # User B sent a newer message at T0+2h; a late unfollow from T0+1h arrives afterward.
        queued_b, _ = outbox.enqueue(
            idempotency_key="queued-key-b",
            recipient_id=SYNTH_LINE_B,
            recipient_display_name="Synth B",
            message_kind="care_reply",
            payload=[{"type": "text", "text": "pending followup b"}],
            channel_basic_id="@484hmkqs",
        )
        fe.mark_followup_outbox(conn, queued_b)
        fe.record_follow_state(
            conn,
            account_slug="black_liquidity",
            line_user_id=SYNTH_LINE_B,
            state="message",
            event_at=T0 + timedelta(hours=2),
        )

        # Event 10: unfollow A (newer) -> cancels queued_id, leaves sent_id untouched.
        # Event 11: late unfollow B (T0+1h < T0+2h message) -> must NOT cancel queued_b.
        # Event 12: follow A (T0+3h > T0+1h unfollow) -> lifts block for A.
        events = [
            {
                "id": 10,
                "account_slug": "black_liquidity",
                "line_user_id": SYNTH_LINE_A,
                "event_type": "unfollow",
                "event_at": (T0 + timedelta(hours=1)).isoformat(),
                "webhook_event_id": "wh-10",
            },
            {
                "id": 11,
                "account_slug": "black_liquidity",
                "line_user_id": SYNTH_LINE_B,
                "event_type": "unfollow",
                "event_at": (T0 + timedelta(hours=1)).isoformat(),
                "webhook_event_id": "wh-11",
            },
        ]
        res = fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            fetch_fn=_make_fetch_stub(events),
        )
        assert res["cancelled_outbox"] == [queued_id]
        assert outbox.get(sent_id)["state"] == "sent"
        assert outbox.get(queued_id)["state"] == "dropped"
        assert outbox.get(queued_id)["last_error"] == "cancelled_line_unfollow"
        assert outbox.get(queued_b)["state"] == "queued"
        assert fe.is_line_user_blocked(conn, account_slug="black_liquidity", line_user_id=SYNTH_LINE_A) is True
        assert fe.is_line_user_blocked(conn, account_slug="black_liquidity", line_user_id=SYNTH_LINE_B) is False

        # Newer follow lifts block for A; an older late unfollow does NOT re-block A.
        events.extend(
            [
                {
                    "id": 12,
                    "account_slug": "black_liquidity",
                    "line_user_id": SYNTH_LINE_A,
                    "event_type": "follow",
                    "event_at": (T0 + timedelta(hours=3)).isoformat(),
                    "webhook_event_id": "wh-12",
                },
                {
                    "id": 13,
                    "account_slug": "black_liquidity",
                    "line_user_id": SYNTH_LINE_A,
                    "event_type": "unfollow",
                    "event_at": (T0 + timedelta(hours=2)).isoformat(),
                    "webhook_event_id": "wh-13",
                },
            ]
        )
        fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            fetch_fn=_make_fetch_stub(events),
        )
        assert fe.is_line_user_blocked(conn, account_slug="black_liquidity", line_user_id=SYNTH_LINE_A) is False
    finally:
        conn.close()


def test_followup_batch_skips_blocked_and_drain_rechecks_at_send_time(tmp_path: Path) -> None:
    fe = _follow_mod()
    db_path = tmp_path / "care_bl_runtime.db"
    _seed_care_followup(db_path, account_slug="black_liquidity", customer_id=SYNTH_LINE_A, last_out_at=T0)
    conn, outbox, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        fe.record_follow_state(
            conn,
            account_slug="black_liquidity",
            line_user_id=SYNTH_LINE_A,
            state="unfollow",
            event_at=T0 + timedelta(hours=2),
        )
        # Also enqueue a queued follow-up directly to verify send-time recheck in drain_outbox_winbox.
        rid, _ = outbox.enqueue(
            idempotency_key="sendtime-fu-1",
            recipient_id=SYNTH_LINE_A,
            recipient_display_name="Synth Trader",
            message_kind="care_reply",
            payload=[{"type": "text", "text": "late sendtime check"}],
            channel_basic_id="@484hmkqs",
        )
        fe.mark_followup_outbox(conn, rid)
    finally:
        conn.close()

    res = care_runner.run_line_oa_followup_batch(
        db_path=db_path,
        account_slug="black_liquidity",
        live_send=False,
        force_outside_hours=True,
        read_oa_fn=lambda *_a, **_k: {"ok": True, "last_direction": "out", "messages": []},
        clock_fn=lambda: T0 + timedelta(hours=30),
    )
    assert res["followed_up_count"] == 0
    assert any(c.get("action") == "suppressed_line_unfollow" for c in res["checked"])

    class _NoSendDriver:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def switch_channel(self, _p: Any) -> tuple[Any, float]:
            return self, 0.0

        def send_messages(self, *_a: Any, **_k: Any) -> None:
            raise AssertionError("blocked user must never be sent a queued follow-up at drain time")

    drain_res = care_outbox.drain_outbox_winbox(
        db_path=db_path,
        live=True,
        account_slug="black_liquidity",
        shared_session=_NoSendDriver(),
    )
    assert drain_res["outcomes"][rid] == "cancelled_line_unfollow"
    conn2, outbox2, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        assert outbox2.get(rid)["state"] == "dropped"
        assert outbox2.get(rid)["last_error"] == "cancelled_line_unfollow"
    finally:
        conn2.close()


def test_line_block_does_not_stop_bl_tiktok_dm_followup(tmp_path: Path) -> None:
    fe = _follow_mod()
    crm = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    line_case = _seed_crm_case(crm, platform="line_oa", channel_slug="black_liquidity", user_id=SYNTH_LINE_A)
    tt_case = _seed_crm_case(crm, platform="tiktok_dm", channel_slug="black_liquidity", user_id="synth_tt_user")

    care_dir = tmp_path / "care"
    care_dir.mkdir()
    bl_db = care_dir / "care_bl_runtime.db"
    conn, _outbox, _ = care_outbox.open_runtime(bl_db, account_slug="black_liquidity")
    try:
        fe.record_follow_state(
            conn,
            account_slug="black_liquidity",
            line_user_id=SYNTH_LINE_A,
            state="unfollow",
            event_at=T0 + timedelta(hours=1),
        )
    finally:
        conn.close()

    sent_calls: list[tuple[str, str]] = []

    def _deliver(**kw: Any) -> dict[str, Any]:
        sent_calls.append((kw["platform"], kw["platform_user_id"]))
        return {"ok": True}

    res = lunar_goal_watchdog.run_goal_watchdog(
        crm,
        now_iso=(T0 + timedelta(hours=30)).isoformat().replace("+00:00", "Z"),
        live_send=True,
        deliver_fn=_deliver,
        care_state_dir=care_dir,
    )
    assert res["ok"] is True
    assert ("tiktok_dm", "synth_tt_user") in sent_calls
    assert ("line_oa", SYNTH_LINE_A) not in sent_calls
    assert any(
        it["case_id"] == line_case["case_id"] and it["event"] == "suppressed_line_unfollow"
        for it in res["items"]
    )
    assert any(it["case_id"] == tt_case["case_id"] and it["event"] == "dm_followup" for it in res["items"])


def test_missing_table_or_db_down_logs_one_line_no_ids_and_continues(tmp_path: Path, capsys: Any) -> None:
    fe = _follow_mod()
    db_path = tmp_path / "care_runtime.db"
    conn, outbox, _ = care_outbox.open_runtime(db_path, account_slug="mooniex")
    try:
        def _boom(**_kw: Any) -> dict[str, Any]:
            return {"ok": False, "error": "table_missing", "detail": f"bad {SYNTH_LINE_A}"}

        res = fe.sync_follow_events_for_account(conn, outbox=outbox, account_slug="mooniex", fetch_fn=_boom)
        assert res["ok"] is False
        assert res["processed"] == 0
    finally:
        conn.close()

    err = capsys.readouterr().err
    lines = [ln for ln in err.splitlines() if ln.strip()]
    assert len(lines) == 1
    assert SYNTH_LINE_A not in err


def test_care_counts_includes_daily_unfollow_and_follow_numbers_only(tmp_path: Path) -> None:
    fe = _follow_mod()
    for fname in ("care_runtime.db", "care_bl_runtime.db"):
        db = tmp_path / fname
        c = sqlite3.connect(db)
        c.execute("CREATE TABLE care_outbox (state, created_at, sent_at, recipient_id, last_error)")
        c.execute("CREATE TABLE care_queue (received_at, customer_id, text, display_name)")
        c.execute("CREATE TABLE care_escalations (round_id, customer_id, reason, state)")
        fe.ensure_follow_state_tables(c)
        if fname == "care_runtime.db":
            c.executemany(
                "INSERT INTO care_follow_event_counts (account_slug, event_id, event_date_th, event_type) VALUES (?,?,?,?)",
                [
                    ("mooniex", 1, "2026-12-23", "unfollow"),
                    ("mooniex", 2, "2026-12-23", "unfollow"),
                    ("mooniex", 3, "2026-12-23", "follow"),
                ],
            )
        c.commit()
        c.close()

    now = datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc)
    out = care_counts.build(tmp_path, now=now, days=7)
    mx = out["accounts"]["mooniex"]
    assert mx["days"]["2026-12-23"] == {"follows": 1, "unfollows": 2}
    assert mx["follow_events"] == {"unfollows": 2, "follows": 1}
    assert out["accounts"]["black_liquidity"]["follow_events"] == {"unfollows": 0, "follows": 0}
    assert SYNTH_LINE_A not in json.dumps(out)


def test_crash_during_state_or_cancel_retries_and_counts_once(tmp_path: Path, capsys: Any) -> None:
    fe = _follow_mod()
    db_path = tmp_path / "care_bl_runtime.db"
    conn, outbox, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        queued_id, _ = outbox.enqueue(
            idempotency_key="retry-q-1",
            recipient_id=SYNTH_LINE_A,
            recipient_display_name="Synth Trader",
            message_kind="care_reply",
            payload=[{"type": "text", "text": "retry me"}],
            channel_basic_id="@484hmkqs",
        )
        fe.mark_followup_outbox(conn, queued_id)
        events = [
            {
                "id": 1,
                "account_slug": "black_liquidity",
                "line_user_id": SYNTH_LINE_A,
                "event_type": "unfollow",
                "event_at": (T0 + timedelta(hours=1)).isoformat(),
                "webhook_event_id": "wh-r1",
            }
        ]
        attempts = {"state": 0, "cancel": 0}

        def _flaky_state(*args: Any, **kw: Any) -> tuple[bool, str]:
            attempts["state"] += 1
            if attempts["state"] == 1:
                raise sqlite3.OperationalError(f"database is locked {SYNTH_LINE_A}")
            return fe.record_follow_state(*args, **kw)

        def _flaky_cancel(*args: Any, **kw: Any) -> list[int]:
            attempts["cancel"] += 1
            if attempts["cancel"] == 1:
                raise sqlite3.OperationalError(f"database is locked {SYNTH_LINE_A}")
            return fe.cancel_queued_line_followups(*args, **kw)

        r1 = fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            fetch_fn=_make_fetch_stub(events),
            state_fn=_flaky_state,
            cancel_fn=_flaky_cancel,
        )
        assert r1["ok"] is False and r1["cursor_after"] == 0 and r1["processed"] == 0

        r2 = fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            fetch_fn=_make_fetch_stub(events),
            state_fn=_flaky_state,
            cancel_fn=_flaky_cancel,
        )
        assert r2["ok"] is False and r2["cursor_after"] == 0 and r2["processed"] == 0

        r3 = fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            fetch_fn=_make_fetch_stub(events),
            state_fn=_flaky_state,
            cancel_fn=_flaky_cancel,
        )
        assert r3["ok"] is True and r3["cursor_after"] == 1 and r3["processed"] == 1
        assert r3["cancelled_outbox"] == [queued_id]
        assert outbox.get(queued_id)["state"] == "dropped"
        cnt = conn.execute("SELECT COUNT(*) FROM care_follow_event_counts").fetchone()[0]
        assert cnt == 1
    finally:
        conn.close()
    err = capsys.readouterr().err
    assert SYNTH_LINE_A not in err
    assert len([ln for ln in err.splitlines() if ln.strip()]) == 2


def test_late_committed_id_picked_up_by_overlap_without_reapplying(tmp_path: Path) -> None:
    fe = _follow_mod()
    crm = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    opened = _seed_crm_case(crm, platform="line_oa", channel_slug="black_liquidity", user_id=SYNTH_LINE_A)
    db_path = tmp_path / "care_bl_runtime.db"
    conn, outbox, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        # Run 1 sees id 6 before id 5 commits.
        ev6 = {
            "id": 6,
            "account_slug": "black_liquidity",
            "line_user_id": SYNTH_LINE_A,
            "event_type": "follow",
            "event_at": (T0 + timedelta(hours=2)).isoformat(),
            "webhook_event_id": "wh-6",
        }
        r1 = fe.sync_follow_events_for_account(
            conn, outbox=outbox, account_slug="black_liquidity", crm_store=crm, fetch_fn=_make_fetch_stub([ev6])
        )
        assert r1["processed"] == 1 and r1["cursor_after"] == 6

        # Run 2: id 5 is now visible; overlap re-reads [0..6], skips id 6, applies id 5 (older event_at -> follow still wins).
        ev5 = {
            "id": 5,
            "account_slug": "black_liquidity",
            "line_user_id": SYNTH_LINE_A,
            "event_type": "unfollow",
            "event_at": (T0 + timedelta(hours=1)).isoformat(),
            "webhook_event_id": "wh-5",
        }
        r2 = fe.sync_follow_events_for_account(
            conn,
            outbox=outbox,
            account_slug="black_liquidity",
            crm_store=crm,
            fetch_fn=_make_fetch_stub([ev5, ev6]),
        )
        assert r2["processed"] == 1 and r2["cursor_after"] == 6
        assert fe.is_line_user_blocked(conn, account_slug="black_liquidity", line_user_id=SYNTH_LINE_A) is False
        cnt = conn.execute("SELECT COUNT(*) FROM care_follow_event_counts").fetchone()[0]
        assert cnt == 2
        line_evs = [e["event_type"] for e in _crm_events_for_case(crm, opened["case_id"]) if e["event_type"].startswith("line_")]
        assert line_evs == ["line_follow", "line_unfollow"]
    finally:
        conn.close()


def test_batches_call_follow_sync_once_and_missing_created_at_keeps_block(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    fe = _follow_mod()
    db_path = tmp_path / "care_bl_runtime.db"
    conn, _outbox, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        fe.record_follow_state(
            conn,
            account_slug="black_liquidity",
            line_user_id=SYNTH_LINE_A,
            state="unfollow",
            event_at=T0 + timedelta(hours=1),
        )
    finally:
        conn.close()

    calls = {"hourly": 0, "followup": 0}

    def _sync_hourly(*_a: Any, **_k: Any) -> dict[str, Any]:
        calls["hourly"] += 1
        return {"ok": True, "processed": 0}

    def _sync_followup(*_a: Any, **_k: Any) -> dict[str, Any]:
        calls["followup"] += 1
        return {"ok": True, "processed": 0}

    def _raising_state(*_a: Any, **_k: Any) -> tuple[bool, str]:
        raise sqlite3.OperationalError(f"locked {SYNTH_LINE_A}")

    # Run hourly batch with 1 inbound message whose created_at is missing/unparseable: block must NOT lift.
    monkeypatch.setattr(care_runner.care_inbox, "_load_claudeflow_supabase_creds", lambda *_a, **_k: (None, None))
    monkeypatch.setattr(care_runner.care_inbox, "_load_line_access_token", lambda *_a, **_k: None)
    monkeypatch.setattr(fe, "record_follow_state", _raising_state)
    hr = care_runner.run_hourly_batch(
        db_path=db_path,
        account_slug="black_liquidity",
        live_send=False,
        force_outside_hours=True,
        fetch_ready_fn=lambda **_k: {
            "ok": True,
            "source": "auto:care_queue",
            "rows": [
                {
                    "id": 99,
                    "status": "ready",
                    "sender_id": SYNTH_LINE_A,
                    "display_name": "Synth Trader",
                    "message_type": "text",
                    "payload": {"text": "hello"},
                    "created_at": "not-a-timestamp",
                }
            ],
        },
        turn_fn=lambda **_k: {"action": "skip", "reason": "test"},
        mark_done_fn=lambda _ids: None,
        drain_fn=lambda **_k: {"ok": True, "outcomes": {}},
        fetch_oa_fn=lambda **_k: {"ok": False, "threads": []},
        read_oa_fn=lambda *_a, **_k: {"ok": False, "messages": []},
        follow_sync_fn=_sync_hourly,
        clock_fn=lambda: T0 + timedelta(hours=5),
    )
    assert hr["ok"] is True
    assert calls["hourly"] == 1

    # Also verify a raising record_follow_state when created_at IS valid logs 1 line without user id and still completes.
    hr2 = care_runner.run_hourly_batch(
        db_path=db_path,
        account_slug="black_liquidity",
        live_send=False,
        force_outside_hours=True,
        fetch_ready_fn=lambda **_k: {
            "ok": True,
            "source": "auto:care_queue",
            "rows": [
                {
                    "id": 100,
                    "status": "ready",
                    "sender_id": SYNTH_LINE_A,
                    "display_name": "Synth Trader",
                    "message_type": "text",
                    "payload": {"text": "hello again"},
                    "created_at": (T0 + timedelta(hours=4)).isoformat(),
                }
            ],
        },
        turn_fn=lambda **_k: {"action": "skip", "reason": "test"},
        mark_done_fn=lambda _ids: None,
        drain_fn=lambda **_k: {"ok": True, "outcomes": {}},
        fetch_oa_fn=lambda **_k: {"ok": False, "threads": []},
        read_oa_fn=lambda *_a, **_k: {"ok": False, "messages": []},
        follow_sync_fn=_sync_hourly,
        clock_fn=lambda: T0 + timedelta(hours=5),
    )
    assert hr2["ok"] is True
    assert calls["hourly"] == 2
    err = capsys.readouterr().err
    assert SYNTH_LINE_A not in err
    assert len([ln for ln in err.splitlines() if ln.strip()]) == 1

    conn2, _outbox2, _ = care_outbox.open_runtime(db_path, account_slug="black_liquidity")
    try:
        assert fe.is_line_user_blocked(conn2, account_slug="black_liquidity", line_user_id=SYNTH_LINE_A) is True
    finally:
        conn2.close()

    care_runner.run_line_oa_followup_batch(
        db_path=db_path,
        account_slug="black_liquidity",
        live_send=False,
        force_outside_hours=True,
        follow_sync_fn=_sync_followup,
        clock_fn=lambda: T0 + timedelta(hours=30),
    )
    assert calls["followup"] == 1
