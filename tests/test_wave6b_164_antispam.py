"""Offline regression tests for `#164` follow-up anti-spam, verified sync, sibling dedup,
CEO post-signup check-in wording, and `#160`/`#159` 1-line runtime fixes.

100% synthetic identifiers (zero real customer PII or secrets).
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.crm.central_crm import CentralCrmStore
from tools import (
    care_outbox,
    care_runner,
    lunar_goal_watchdog as wdog,
    lunar_historical_replay_160 as replay160,
    runcard_friction_audit as friction,
)

APPROVED_CHECKIN = "เป็นยังไงบ้างครับ ติดปัญหาตรงไหนให้แอดมินช่วยเหลือไหมครับ"


def _seed_followup(
    conn: sqlite3.Connection,
    customer_id: str,
    display_name: str,
    *,
    followup_count: int = 0,
    steps_sent: int = 0,
    verified_done: int = 0,
    is_rebate_hold: int = 0,
    last_out_at: str,
    last_followup_at: str = "",
) -> None:
    care_runner._ensure_auxiliary_tables(conn)
    with conn:
        conn.execute(
            "INSERT INTO care_followups "
            "(customer_id, display_name, followup_count, steps_sent, verified_done, "
            "is_rebate_hold, last_out_at, last_followup_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                customer_id,
                display_name,
                followup_count,
                steps_sent,
                verified_done,
                is_rebate_hold,
                last_out_at,
                last_followup_at,
                last_out_at,
            ),
        )


def _enqueue_outbox(
    conn: sqlite3.Connection,
    *,
    idem: str,
    recipient_id: str,
    display_name: str,
    text: str,
    ts_iso: str,
    state: str = "sent",
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO care_outbox "
            "(idempotency_key, channel_basic_id, recipient_id, recipient_display_name, "
            "message_kind, critical, payload_json, state, sent_at, created_at, updated_at) "
            "VALUES (?, '@mock', ?, ?, 'care_reply', 0, ?, ?, ?, ?, ?)",
            (
                idem,
                recipient_id,
                display_name,
                json.dumps([{"type": "text", "text": text}], ensure_ascii=False),
                state,
                ts_iso,
                ts_iso,
                ts_iso,
            ),
        )


def test_sync_verified_from_crm_and_suppress_c16_double_row_timeline(tmp_path: Path) -> None:
    """Reproduces the C-16 verified-in-CRM + two-row care_followups timeline (synthetic IDs)."""
    now = datetime(2026, 12, 30, 7, 34, tzinfo=timezone.utc)  # 14:34 TH
    old = (now - timedelta(hours=36)).isoformat()
    crm = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    crm.upsert_turn(
        {
            "ts": (now - timedelta(days=3)).isoformat(),
            "platform": "line_oa",
            "channel_slug": "black_liquidity",
            "platform_user_id": "U_synth_c16_crm",
            "display_name": "นายทดสอบ C-16",
            "crm_patch": {
                "broker": "exness",
                "stage": "rebate_cycle_complete",
                "outcome_status": "success",
                "mt5_account_id": "99001122",
            },
        }
    )

    db = tmp_path / "care.db"
    conn, _ob, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    _seed_followup(conn, "U_synth_c16_a", "นายทดสอบ C-16", last_out_at=old)
    _seed_followup(conn, "U_synth_c16_b", "นายทดสอบ  C-16", last_out_at=old)
    conn.close()

    res = care_runner.run_line_oa_followup_batch(
        db_path=db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        crm_store=crm,
        read_oa_fn=lambda *_a, **_k: {"ok": True, "last_direction": "out", "messages": []},
        drain_fn=lambda **_k: {"ok": True},
        clock_fn=lambda: now,
    )
    assert res["followed_up_count"] == 0
    assert res["verified_sync"]["synced"] == 2

    conn, outbox, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    rows = conn.execute("SELECT customer_id, verified_done FROM care_followups ORDER BY customer_id").fetchall()
    assert rows == [("U_synth_c16_a", 1), ("U_synth_c16_b", 1)]
    assert outbox.pending() == []
    conn.close()


def test_sync_verified_from_case_json_and_outbox_and_live_oa_veto(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 8, 0, tzinfo=timezone.utc)
    old = (now - timedelta(hours=30)).isoformat()

    case_dir = tmp_path / "cases" / "black_liquidity-synth1"
    case_dir.mkdir(parents=True)
    (case_dir / "case.json").write_text(
        json.dumps(
            {
                "customer_id": "U_case_a",
                "display_name": "เคส เจสัน",
                "account": "black_liquidity",
                "messages": [],
                "chat_on_screen": [
                    {"direction": "out", "text": "พอร์ตเริ่มได้รับเงินคืนรีเบตเรียบร้อยแล้วครับ"}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    db = tmp_path / "care.db"
    conn, _ob, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    # Pair 1: matched via case.json on U_case_a -> propagates to sibling U_case_b
    _seed_followup(conn, "U_case_a", "เคส เจสัน", last_out_at=old)
    _seed_followup(conn, "U_case_b", "เคส  เจสัน", last_out_at=old)
    # Pair 2: matched via care_outbox text
    _seed_followup(conn, "U_ob_a", "เคส เอ้าท์บ็อกซ์", last_out_at=old)
    _enqueue_outbox(
        conn,
        idem="ob-ver-1",
        recipient_id="U_ob_a",
        display_name="เคส เอ้าท์บ็อกซ์",
        text="ยืนยันพอร์ตเรียบร้อยแล้วครับ",
        ts_iso=old,
    )
    # Pair 3: NOT in DB/case.json yet, caught by live OA veto -> sets verified_done=1 on BOTH siblings
    _seed_followup(conn, "U_live_a", "เคส ไลฟ์", last_out_at=(now - timedelta(hours=31)).isoformat())
    _seed_followup(conn, "U_live_b", "เคส ไลฟ์", last_out_at=(now - timedelta(hours=30)).isoformat())
    # Sibling-already-verified propagation
    _seed_followup(conn, "U_sib_ver_1", "เคส ซิบลิง", verified_done=1, last_out_at=old)
    _seed_followup(conn, "U_sib_ver_2", "เคส ซิบลิง", verified_done=0, last_out_at=old)
    sync_res = care_runner.sync_verified_care_followups(conn, case_dirs=[tmp_path / "cases"], now_utc=now)
    assert sync_res["synced"] == 4
    conn.close()

    res = care_runner.run_line_oa_followup_batch(
        db_path=db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        case_dirs=[tmp_path / "cases"],
        read_oa_fn=lambda name, **_k: {
            "ok": True,
            "last_direction": "out",
            "messages": [{"direction": "out", "text": "ผูกพอร์ตเรียบร้อยแล้วนะครับ"}],
        },
        drain_fn=lambda **_k: {"ok": True},
        clock_fn=lambda: now,
    )
    assert res["followed_up_count"] == 0
    actions = {c["customer_id"]: c["action"] for c in res["checked"]}
    assert actions["U_live_b"] == "suppressed_already_verified_in_chat"
    assert actions["U_live_a"] == "suppressed_duplicate_display_name"

    conn, outbox, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    for cid in ("U_case_a", "U_case_b", "U_ob_a", "U_live_a", "U_live_b", "U_sib_ver_2"):
        ver = conn.execute("SELECT verified_done FROM care_followups WHERE customer_id=?", (cid,)).fetchone()[0]
        assert ver == 1, cid
    assert outbox.pending() == []
    conn.close()


def test_24h_cross_engine_cooldown_and_trailing_out_cap_and_sibling_dedup(tmp_path: Path) -> None:
    """Blocks 11:49 -> 14:34 (2h45m) double-hit via CRM/outbox/sibling & >=3 trailing outbound bubbles."""
    now = datetime(2026, 12, 30, 7, 34, tzinfo=timezone.utc)  # 14:34 TH
    t_1149 = datetime(2026, 12, 30, 4, 49, tzinfo=timezone.utc).isoformat()  # 11:49 TH (2h45m ago)
    old = (now - timedelta(hours=36)).isoformat()

    crm = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    crm.upsert_turn(
        {
            "ts": t_1149,
            "platform": "line_oa",
            "channel_slug": "black_liquidity",
            "platform_user_id": "U_crm_cool",
            "display_name": "คูลดาวน์ ซีอาร์เอ็ม",
            "action": "followup",
            "outbound_summary": "ข้อความทักเมื่อ 11:49",
            "crm_patch": {"stage": "contacted"},
        }
    )

    db = tmp_path / "care.db"
    conn, _ob, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    # 1. Blocked by CRM event 2h45m ago
    _seed_followup(conn, "U_crm_cool", "คูลดาวน์ ซีอาร์เอ็ม", last_out_at=old)
    # 2. Blocked by sibling row's care_outbox message 2h45m ago
    _seed_followup(conn, "U_sib_cool_a", "คูลดาวน์ พี่น้อง", last_out_at=old)
    _seed_followup(conn, "U_sib_cool_b", "คูลดาวน์ พี่น้อง", last_out_at=old)
    _enqueue_outbox(conn, idem="cool-1", recipient_id="U_sib_cool_a", display_name="คูลดาวน์ พี่น้อง", text="ทักไปเมื่อกี้", ts_iso=t_1149)
    # 3. Blocked by sibling row having followup_count >= 2
    _seed_followup(conn, "U_fu_cap_a", "ลิมิต พี่น้อง", followup_count=2, last_out_at=old)
    _seed_followup(conn, "U_fu_cap_b", "ลิมิต พี่น้อง", followup_count=0, last_out_at=old)
    # 4. Blocked by >=3 trailing outbound bubbles split across sibling rows in care_outbox
    _seed_followup(conn, "U_trail_a", "บับเบิล เต็ม", last_out_at=old)
    _seed_followup(conn, "U_trail_b", "บับเบิล เต็ม", last_out_at=old)
    for idx, (rid, hrs) in enumerate((("U_trail_a", 40), ("U_trail_b", 38), ("U_trail_a", 36))):
        _enqueue_outbox(
            conn,
            idem=f"trail-{idx}",
            recipient_id=rid,
            display_name="บับเบิล เต็ม",
            text=f"ออก {idx}",
            ts_iso=(now - timedelta(hours=hrs)).isoformat(),
        )
    # 5. Live OA >=3 trailing outbound bubbles
    _seed_followup(conn, "U_oa_trail", "บับเบิล ไลฟ์", last_out_at=old)
    # 6. Eligible sibling pair -> exactly ONE sent, using approved post-signup wording when steps_sent=1
    _seed_followup(conn, "U_ok_a", "ลูกค้า ทดสอบ", steps_sent=1, last_out_at=(now - timedelta(hours=30)).isoformat())
    _seed_followup(conn, "U_ok_b", "ลูกค้า ทดสอบ", steps_sent=1, last_out_at=(now - timedelta(hours=28)).isoformat())
    conn.close()

    def _read_oa(name: str, **_k: Any) -> dict[str, Any]:
        if name == "บับเบิล ไลฟ์":
            return {
                "ok": True,
                "last_direction": "out",
                "messages": [
                    {"direction": "in", "text": "สนใจครับ"},
                    {"direction": "out", "text": "1"},
                    {"direction": "out", "text": "2"},
                    {"direction": "out", "text": "3"},
                ],
            }
        return {"ok": True, "last_direction": "out", "messages": [{"direction": "out", "text": "1"}]}

    res = care_runner.run_line_oa_followup_batch(
        db_path=db,
        account_slug="black_liquidity",
        live_send=True,
        force_outside_hours=True,
        crm_store=crm,
        read_oa_fn=_read_oa,
        drain_fn=lambda **_k: {"ok": True},
        max_per_run=10,
        clock_fn=lambda: now,
    )
    by_id = {c["customer_id"]: c for c in res["checked"]}
    assert by_id["U_crm_cool"]["action"] == "suppressed_24h_cross_engine_cooldown"
    assert by_id["U_sib_cool_a"]["action"] == "suppressed_24h_cross_engine_cooldown"
    assert by_id["U_sib_cool_b"]["action"] == "suppressed_24h_cross_engine_cooldown"
    assert by_id["U_fu_cap_b"]["action"] == "suppressed_sibling_followup_cap"
    assert by_id["U_trail_a"]["action"] == "suppressed_trailing_out_cap"
    assert by_id["U_trail_b"]["action"] == "suppressed_trailing_out_cap"
    assert by_id["U_oa_trail"]["action"] == "suppressed_trailing_out_cap"
    assert by_id["U_ok_a"]["action"] == "suppressed_duplicate_display_name"
    assert by_id["U_ok_b"]["action"] == "followed_up"
    assert by_id["U_ok_b"]["text"] == APPROVED_CHECKIN
    assert "ยังสนใจอยู่ไหมครับ" not in by_id["U_ok_b"]["text"]
    assert "สะดวกเทรดโบรกไหน" not in by_id["U_ok_b"]["text"]
    assert res["followed_up_count"] == 1

    conn, _ob, _p = care_outbox.open_runtime(db, account_slug="black_liquidity")
    for capped_id in ("U_fu_cap_b", "U_trail_a", "U_trail_b", "U_oa_trail"):
        fu = conn.execute("SELECT followup_count FROM care_followups WHERE customer_id=?", (capped_id,)).fetchone()[0]
        assert fu == 2, capped_id
    conn.close()


def test_watchdog_sync_cooldown_cap_and_approved_post_signup_wording(tmp_path: Path) -> None:
    now = datetime(2026, 12, 30, 7, 34, tzinfo=timezone.utc)
    t_1149 = datetime(2026, 12, 30, 4, 49, tzinfo=timezone.utc).isoformat()
    old = (now - timedelta(hours=36)).isoformat()

    care_db = tmp_path / "care.db"
    conn, _ob, _p = care_outbox.open_runtime(care_db, account_slug="black_liquidity")
    _seed_followup(conn, "U_wd_a", "ลูกค้า วอชด็อก", last_out_at=old)
    _seed_followup(conn, "U_wd_b", "ลูกค้า  วอชด็อก", last_out_at=old)
    assert wdog.sync_verified_to_care_db("black_liquidity", "U_wd_a", "", care_db_path=care_db) is True
    assert conn.execute("SELECT verified_done FROM care_followups WHERE customer_id='U_wd_a'").fetchone()[0] == 1
    assert conn.execute("SELECT verified_done FROM care_followups WHERE customer_id='U_wd_b'").fetchone()[0] == 1

    _seed_followup(conn, "U_wd_cool_a", "คูลดาวน์ วอช", last_out_at=t_1149)
    _seed_followup(conn, "U_wd_cool_b", "คูลดาวน์ วอช", last_out_at=old)
    conn.close()

    crm = CentralCrmStore(sqlite_path=tmp_path / "crm.sqlite3")
    hrs = wdog._recent_cross_engine_outbound_hours(
        crm,
        case_id=None,
        channel_slug="black_liquidity",
        platform_user_id="U_wd_cool_b",
        display_name="คูลดาวน์ วอช",
        ref_dt=now,
        care_db_path=care_db,
    )
    assert hrs is not None and hrs == pytest.approx(2.75, abs=0.05)

    # Wording lock: post-signup / verified ALWAYS uses exact approved CEO sentence
    for kw in (
        {"waiting_for": "exness_3d_approval", "next_action_type": "exness_72h_checkin", "blocker_code": "none", "followup_round": 1},
        {"waiting_for": "first_trade", "next_action_type": "dm_followup", "blocker_code": "none", "followup_round": 2},
        {"waiting_for": "none", "next_action_type": "dm_followup", "blocker_code": "none", "followup_round": 2, "mt5_id": "55667788"},
        {"waiting_for": "none", "next_action_type": "dm_followup", "blocker_code": "none", "followup_round": 2, "verified_or_signed_up": True},
    ):
        msg = wdog.build_problem_aware_message(**kw)
        assert msg == APPROVED_CHECKIN
        assert "ยังสนใจอยู่ไหมครับ" not in msg
        assert "สะดวกเทรดโบรกไหน" not in msg

    # Watchdog Lane B suppresses trailing_out_count >= 3 and <24h CRM cooldown
    r_cap = crm.upsert_turn(
        {
            "ts": old,
            "platform": "tiktok_dm",
            "channel_slug": "black_liquidity",
            "platform_user_id": "@synth_cap",
            "display_name": "Cap User",
            "waiting_for": "mt5_id",
            "next_action_type": "dm_followup",
            "next_action_at": old,
            "crm_patch": {"stage": "contacted"},
        }
    )
    r_cool = crm.upsert_turn(
        {
            "ts": t_1149,
            "platform": "tiktok_dm",
            "channel_slug": "black_liquidity",
            "platform_user_id": "@synth_cool",
            "display_name": "Cool User",
            "action": "followup",
            "outbound_summary": "ข้อความทักเมื่อ 11:49",
            "waiting_for": "mt5_id",
            "next_action_type": "dm_followup",
            "next_action_at": old,
            "crm_patch": {"stage": "contacted"},
        }
    )
    orig_list = crm.list_due_goal_cases

    def _patched_due(**kw: Any) -> list[dict[str, Any]]:
        rows = orig_list(**kw)
        for row in rows:
            if row["case_id"] == r_cap["case_id"]:
                row["trailing_out_count"] = 3
        return rows

    crm.list_due_goal_cases = _patched_due  # type: ignore[method-assign]
    sent: list[str] = []
    wres = wdog.run_goal_watchdog(
        crm,
        now_iso=now.isoformat(),
        live_send=True,
        deliver_fn=lambda **kw: sent.append(kw["text"]) or {"ok": True},
    )
    assert sent == []
    events = {it["case_id"]: it["event"] for it in wres["items"]}
    assert events[r_cap["case_id"]] == "suppressed_trailing_out_cap"
    assert events[r_cool["case_id"]] == "suppressed_24h_cross_engine_cooldown"
    assert r_cool["case_id"] != r_cap["case_id"]


def test_lunar_historical_replay_160_kwonly_folder() -> None:
    seen: dict[str, Any] = {}

    class _FakeModKw:
        @staticmethod
        def plan_lunar_turn(messages: Any, *, channel_slug: str = "", folder: str = "") -> Any:
            seen["kw_folder"] = folder
            seen["channel"] = channel_slug
            return SimpleNamespace(action="reply", stage="s1", broker="exness", bubbles=("ok",), reply_text="ok", crm_patch={})

    class _FakeModNoFolder:
        @staticmethod
        def plan_lunar_turn(messages: Any, *, channel_slug: str = "") -> Any:
            return SimpleNamespace(action="reply", stage="s1", broker="xm", bubbles=("ok2",), reply_text="ok2", crm_patch={})

    out_kw = replay160._run_case(_FakeModKw, [{"direction": "in", "text": "hi"}], folder="case-dir")
    assert out_kw["bubbles"] == ["ok"]
    assert seen == {"kw_folder": "case-dir", "channel": "black_liquidity"}

    out_nf = replay160._run_case(_FakeModNoFolder, [{"direction": "in", "text": "hi"}], folder="ignored")
    assert out_nf["bubbles"] == ["ok2"]


def test_runcard_friction_audit_placeholders_pg_and_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    executed: list[tuple[str, tuple[Any, ...]]] = []

    class _FakeDbPgCursor:
        """Matches lib.db_pg cursor contract (no .description attribute; accepts ? via wrapper)."""

        def fetchall(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": 1,
                    "from_role": "coo",
                    "from_session": "s1",
                    "to_role": "cto",
                    "to_session": "s2",
                    "body": "test",
                    "created_at": "2026-12-30T00:00:00Z",
                }
            ]

    class _FakeSqliteCursor:
        def fetchall(self) -> list[tuple[Any, ...]]:
            return [(1, "coo", "s1", "cto", "s2", "test", "2026-12-30T00:00:00Z")]

    class _FakeConn:
        mode = "pg"

        def execute(self, sql: str, params: tuple[Any, ...]) -> Any:
            executed.append((sql, params))
            return _FakeDbPgCursor() if self.mode == "pg" else _FakeSqliteCursor()

    conn = _FakeConn()

    @contextmanager
    def _fake_get_conn(readonly: bool = True):
        yield conn

    import lib.db as hub_db

    monkeypatch.setattr(hub_db, "get_conn", _fake_get_conn)
    rows, missing = friction.load_hub_letters(since_iso="2026-12-23T00:00:00Z")
    assert missing == []
    assert len(rows) == 1
    assert rows[0]["from_role"] == "coo"
    assert "?" in executed[0][0]
    assert "%s" not in executed[0][0]

    executed.clear()
    conn.mode = "sqlite"
    rows_sq, missing_sq = friction.load_hub_letters(since_iso="2026-12-23T00:00:00Z")
    assert missing_sq == []
    assert len(rows_sq) == 1
    assert rows_sq[0]["from_role"] == "coo"
    assert "?" in executed[0][0]
    assert "%s" not in executed[0][0]
