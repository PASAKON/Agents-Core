"""Offline tests for Spend Control §11 Parts A/B/F + §12 + §13 (worktrees/spend-ledger-ab)."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.spend_ledger import BKK, SpendLedger, SpendRuleError, compute_allowance  # noqa: E402
from tools import chatgpt_images, flow_image, spend_ledger as cli  # noqa: E402

GATE_PATH = ROOT / "scripts" / "hook-spend-tools-gate.py"
_spec = importlib.util.spec_from_file_location("hook_spend_tools_gate", GATE_PATH)
spend_gate = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(spend_gate)


def test_carry_over_day_week_month_and_month_end_reset():
    # Dec 2026 has 31 days; $80/mo => ~$2.5806/day
    day1 = dt.datetime(2026, 12, 1, 10, 0, tzinfo=BKK)
    s1 = compute_allowance(month_cap=80.0, now=day1, spent_month_to_date=0.0)
    assert s1.days_in_month == 31
    assert abs(s1.available_today - (80.0 / 31.0)) < 1e-4

    # Day 4 unused days 1-3 carry forward inside the same month
    day4 = dt.datetime(2026, 12, 4, 10, 0, tzinfo=BKK)
    s4 = compute_allowance(month_cap=80.0, now=day4, spent_month_to_date=2.0)
    assert abs(s4.available_today - (4 * 80.0 / 31.0 - 2.0)) < 1e-4

    # Month full -> available_today == 0
    s_full = compute_allowance(month_cap=80.0, now=day4, spent_month_to_date=80.0)
    assert s_full.available_today == 0.0

    # Month-end resets to 0 on Jan 1 (unused Dec budget never carries over)
    with SpendLedger(":memory:") as led:
        led.reserve(
            lane="cmo", provider="fal", unit="usd", reserved_amount=10.0,
            reserved_by="cmo-1", now=dt.datetime(2026, 12, 20, 12, 0, tzinfo=BKK),
        )
        jan1 = dt.datetime(2027, 1, 1, 10, 0, tzinfo=BKK)
        s_jan = led.allowance("usd", 80.0, now=jan1)
        assert s_jan.spent_month == 0.0
        assert abs(s_jan.available_today - (80.0 / 31.0)) < 1e-4


def test_reserve_settle_release_and_grant_expiry():
    with SpendLedger(":memory:") as led:
        now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=BKK)
        sid = led.reserve(
            lane="cmo", provider="fal", unit="usd", reserved_amount=5.0,
            reserved_by="cmo-1", now=now,
        )
        assert led.spent_totals("usd", now)[0] == 5.0
        led.settle(sid, 2.5, now=now)
        assert led.spent_totals("usd", now)[0] == 2.5

        sid2 = led.reserve(
            lane="cmo", provider="fal", unit="usd", reserved_amount=3.0,
            reserved_by="cmo-1", now=now,
        )
        led.release(sid2, now=now)
        assert led.spent_totals("usd", now)[0] == 2.5

        # Day grant expires at midnight BKK; week grant expires Sunday 24:00 BKK (clipped to month end).
        led.record_grant(card_id="RUN-20261210-0001-abcd", lane="cmo", unit="usd", amount=10.0, granted_at=now, scope="day")
        dg, wg = led.active_grants("usd", now, lane="cmo")
        assert dg == 10.0 and wg == 0.0
        dec11 = dt.datetime(2026, 12, 11, 0, 1, tzinfo=BKK)
        assert led.active_grants("usd", dec11, lane="cmo") == (0.0, 0.0)

        led.record_grant(card_id="RUN-20261210-0002-abcd", lane="cmo", unit="usd", amount=15.0, granted_at=now, scope="week")
        assert led.active_grants("usd", dec11, lane="cmo") == (0.0, 15.0)
        mon_next = dt.datetime(2026, 12, 14, 0, 1, tzinfo=BKK)
        assert led.active_grants("usd", mon_next, lane="cmo") == (0.0, 0.0)

        # scope='month' strictly refused (month cap is hard)
        with pytest.raises(SpendRuleError, match="month cap is hard"):
            led.record_grant(card_id="RUN-20261210-0003-abcd", lane="cmo", unit="usd", amount=50.0, granted_at=now, scope="month")


def test_waste_rules_maker_cannot_self_grade_and_third_redo_paid_only():
    with SpendLedger(":memory:") as led:
        s1 = led.reserve(lane="cmo", provider="flow", unit="flow_credits", reserved_amount=55.0, reserved_by="cmo-maker")
        # Maker cannot grade itself used or rejected
        with pytest.raises(SpendRuleError, match="maker cannot grade"):
            led.grade_result(s1, result="used", set_by="cmo-maker")
        with pytest.raises(SpendRuleError, match="maker cannot grade"):
            led.grade_result(s1, result="rejected", set_by="cmo-maker", cause="prompt")
        # Rejected requires a valid cause
        with pytest.raises(SpendRuleError, match="cause"):
            led.grade_result(s1, result="rejected", set_by="cmo-qc")

        led.grade_result(s1, result="rejected", set_by="cmo-qc", cause="prompt")
        s2 = led.reserve(lane="cmo", provider="flow", unit="flow_credits", reserved_amount=55.0, reserved_by="cmo-maker", redo_of=s1)
        led.grade_result(s2, result="rejected", set_by="cmo-qc", cause="reference_continuity")

        # Default OFF: third attempt allowed when refuse_third_redo=False
        s3_off = led.reserve(lane="cmo", provider="flow", unit="flow_credits", reserved_amount=55.0, reserved_by="cmo-maker", redo_of=s1, refuse_third_redo=False)
        assert s3_off.startswith("sp-")

        # Opt-in ON: third paid attempt (>0) refused
        with pytest.raises(SpendRuleError, match="third attempt refused"):
            led.reserve(lane="cmo", provider="flow", unit="flow_credits", reserved_amount=55.0, reserved_by="cmo-maker", redo_of=s1, refuse_third_redo=True)

        # 0-credit Flow image is EXEMPT even when refuse_third_redo=True
        s3_free = led.reserve(lane="cmo", provider="flow", unit="flow_images", reserved_amount=0.0, reserved_by="cmo-maker", redo_of=s1, refuse_third_redo=True)
        assert s3_free.startswith("sp-")


def test_grant_prepare_and_record_cli(tmp_path: Path, capsys, monkeypatch):
    from tools import ask_run

    db = tmp_path / "ledger.sqlite3"
    assert cli.main(["--db", str(db), "grant-prepare", "--lane", "cmo", "--unit", "usd", "--amount", "10", "--why", "extra shoot", "--scope", "day"]) == 0
    prep = json.loads(capsys.readouterr().out)
    argv = prep["argv"]
    assert "--template" in argv and "grant" in argv and "--fields" in argv
    assert "--unit" not in argv and "--amount" not in argv

    # Must parse cleanly through real tools/ask_run.py create --dry-run!
    ask_args = argv[argv.index("tools/ask_run.py") + 1 :] + ["--dry-run"]
    monkeypatch.setenv("CXO_ROLE", "cto")
    monkeypatch.setenv("CXO_SESSION_ID", "c93d9ff5")
    parsed_body = ask_run.prepare_ask(ask_run._parser().parse_args(ask_args), [])
    assert parsed_body["template"] == "grant"
    assert parsed_body["risk"] == "red"
    assert parsed_body["fields"]["can_do"] == "grant 10 usd for lane=cmo scope=day"

    # Unrelated red card (e.g. disk cleanup) MUST be refused!
    unrelated_red = lambda cid: {"id": cid, "status": "done", "risk": "red", "template": "delete", "fields": {"title": "disk cleanup"}}  # noqa: E731
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0107-e3ff",
         "--lane", "cmo", "--unit", "usd", "--amount", "10", "--scope", "day"],
        card_fetcher=unrelated_red,
    ) == 2

    # Grant card with wrong risk, wrong unit, amount overflow, wrong lane, or wrong scope MUST be refused!
    good_fields = {"title": "Grant 10 usd for cmo (day)", "can_do": "grant 10 usd for lane=cmo scope=day", "must_ask": "cap"}
    good_fetch = lambda cid: {"id": cid, "status": "done", "risk": "red", "template": "grant", "lane": "cmo", "fields": good_fields}  # noqa: E731
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cmo", "--unit", "usd", "--amount", "10", "--scope", "day"],
        card_fetcher=lambda cid: {**good_fetch(cid), "risk": "amber"},
    ) == 2
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cmo", "--unit", "flow_credits", "--amount", "10", "--scope", "day"],
        card_fetcher=good_fetch,
    ) == 2
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cmo", "--unit", "usd", "--amount", "15", "--scope", "day"],
        card_fetcher=good_fetch,
    ) == 2
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cto", "--unit", "usd", "--amount", "10", "--scope", "day"],
        card_fetcher=good_fetch,
    ) == 2
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cmo", "--unit", "usd", "--amount", "10", "--scope", "week"],
        card_fetcher=good_fetch,
    ) == 2

    # Legacy --expires-end-of-month refused
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cmo", "--unit", "usd", "--amount", "10", "--expires-end-of-month"],
        card_fetcher=good_fetch,
    ) == 2

    # Verified matching red/done grant card succeeds once, duplicate card_id replay MUST be refused!
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cmo", "--unit", "usd", "--amount", "10", "--scope", "day"],
        card_fetcher=good_fetch,
    ) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["card_id"] == "RUN-20261226-0002-beef" and rec["scope"] == "day"
    assert cli.main(
        ["--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
         "--lane", "cmo", "--unit", "usd", "--amount", "10", "--scope", "day"],
        card_fetcher=good_fetch,
    ) == 2

    # CLI without --db and without ORG_DB_URL persists to DEFAULT_DB (never :memory:)!
    default_db = tmp_path / "default_ledger.sqlite3"
    monkeypatch.setattr(cli, "DEFAULT_DB", default_db)
    monkeypatch.delenv("ORG_DB_URL", raising=False)
    assert cli.main(["reserve", "--lane", "cmo", "--provider", "fal", "--unit", "usd", "--amount", "2.5", "--by", "cmo-1"]) == 0
    sid = json.loads(capsys.readouterr().out)["spend_id"]
    assert default_db.is_file()
    assert cli.main(["settle", "--spend-id", sid, "--actual", "1.75"]) == 0
    capsys.readouterr()
    assert cli.main(["status", "--unit", "usd", "--month-cap", "80"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["spent_month"] == 1.75


def test_spend_tools_gate_off_by_default_and_blocks_retirable():
    ev_bad = {"tool_name": "Bash", "tool_input": {"command": "python3 scripts/gen-alien-character.py"}}
    ev_ok = {"tool_name": "Bash", "tool_input": {"command": "python3 tools/fal_image.py --dry-run"}}
    # Off by default
    assert spend_gate.decide(ev_bad, environ={})[0] == 0
    # On: blocks undeclared one-off, allows declared pipe
    code, msg = spend_gate.decide(ev_bad, environ={"ORG_SPEND_GATE_ON": "1"})
    assert code == 2 and "config/spend-tools.txt" in msg
    assert spend_gate.decide(ev_ok, environ={"ORG_SPEND_GATE_ON": "1"})[0] == 0


def test_flow_image_daily_cap_and_no_paid_fallback(tmp_path: Path):
    ctr = tmp_path / "flow_img.json"
    day = dt.datetime(2026, 12, 26, 10, 0, tzinfo=BKK)
    r1 = flow_image.check_and_optionally_record("nano-banana-3-2k", count=299, counter_path=ctr, record=True, now=day)
    assert r1["allowed"] is True and r1["remaining"] == 1 and r1["paid_fallback"] is False
    r2 = flow_image.check_and_optionally_record("nano-banana-3-2k", count=2, counter_path=ctr, record=True, now=day)
    assert r2["allowed"] is False and r2["paid_fallback"] is False and r2["cost_credits"] == 0
    # Next BKK day resets cleanly
    next_day = dt.datetime(2026, 12, 27, 0, 5, tzinfo=BKK)
    r3 = flow_image.check_and_optionally_record("nano-banana-3-2k", count=1, counter_path=ctr, record=True, now=next_day)
    assert r3["allowed"] is True and r3["used"] == 1

    # Shared 2.1 + 2-lite cap of 1,000/day
    assert flow_image.check_and_optionally_record("nano-banana-2.1", count=600, counter_path=ctr, record=True, now=day)["allowed"] is True
    assert flow_image.check_and_optionally_record("nano-banana-2-lite", count=401, counter_path=ctr, record=True, now=day)["allowed"] is False


def test_chatgpt_images_50pct_codex_guard(tmp_path: Path):
    feed = tmp_path / "codex-usage.json"
    feed.write_text(json.dumps({"five_hour_pct": 52.5}), encoding="utf-8")
    ok, msg = chatgpt_images.check_codex_5h_allowance(usage_path=feed, max_pct=50.0)
    assert ok is False and "52.5%" in msg

    feed.write_text(json.dumps({"five_hour_pct": 20.0}), encoding="utf-8")
    ok2, _msg2 = chatgpt_images.check_codex_5h_allowance(usage_path=feed, max_pct=50.0)
    assert ok2 is True

    # Real /opt/usage/codex-usage.json payload shape (tools/quota.py: primary.utilization)
    feed.write_text(json.dumps({"primary": {"utilization": 55.0}}), encoding="utf-8")
    ok3, msg3 = chatgpt_images.check_codex_5h_allowance(usage_path=feed, max_pct=50.0)
    assert ok3 is False and "55.0%" in msg3

    feed.write_text(json.dumps({"primary": {"utilization": 12.0}}), encoding="utf-8")
    ok4, _msg4 = chatgpt_images.check_codex_5h_allowance(usage_path=feed, max_pct=50.0)
    assert ok4 is True


def test_hard_monthly_cap_and_grant_scopes_clip_to_month_room():
    # Dec 2026 (31 days), Dec 10 is Thursday (week ends Sunday Dec 13).
    now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=BKK)
    # Deprecated month_grants MUST NEVER raise month_room or available_today!
    s_hard = compute_allowance(month_cap=100.0, now=now, spent_month_to_date=100.0, month_grants=50.0)
    assert s_hard.month_room == 0.0 and s_hard.available_today == 0.0 and s_hard.month_grants == 0.0

    # Day grant raises day_room only; week grant raises day_room + week_room; both clipped to month_room.
    s_day = compute_allowance(month_cap=310.0, now=now, spent_month_to_date=100.0, day_grants=20.0)
    assert s_day.month_room == 210.0 and s_day.day_room == 20.0 and s_day.week_room == 30.0
    assert s_day.available_today == 20.0

    s_wk = compute_allowance(month_cap=310.0, now=now, spent_month_to_date=100.0, week_grants=40.0)
    assert s_wk.month_room == 210.0 and s_wk.day_room == 40.0 and s_wk.week_room == 70.0
    assert s_wk.available_today == 40.0

    # Clipped to remaining month_room even when day/week grant exceeds month_room
    s_clip = compute_allowance(month_cap=110.0, now=now, spent_month_to_date=100.0, week_grants=80.0)
    assert s_clip.month_room == 10.0 and s_clip.day_room > 10.0 and s_clip.week_room > 10.0
    assert s_clip.available_today == 10.0


def test_redo_ancestor_chain_and_reserved_state_machine():
    with SpendLedger(":memory:") as led:
        s1 = led.reserve(lane="cmo", provider="flow", unit="flow_credits", reserved_amount=50.0, reserved_by="maker")
        led.grade_result(s1, result="rejected", set_by="qc", cause="prompt")
        s2 = led.reserve(lane="cmo", provider="flow", unit="flow_credits", reserved_amount=50.0, reserved_by="maker", redo_of=s1)
        led.grade_result(s2, result="rejected", set_by="qc", cause="model_limit")

        # Passing redo_of=s2 (grandchild chain) must see both s1 and s2 rejected and block attempt 3!
        with pytest.raises(SpendRuleError, match="third attempt refused"):
            led.reserve(
                lane="cmo", provider="flow", unit="flow_credits", reserved_amount=50.0,
                reserved_by="maker", redo_of=s2, refuse_third_redo=True,
            )

        # settle/release require status='reserved'; releasing a settled row must fail & preserve amount.
        led.settle(s1, 42.5)
        with pytest.raises(SpendRuleError, match="cannot release"):
            led.release(s1)
        assert led.get_entry(s1)["status"] == "settled"
        assert led.get_entry(s1)["settled_amount"] == 42.5
        with pytest.raises(SpendRuleError, match="cannot settle"):
            led.settle(s1, 10.0)


def test_postgres_spend_ledger_advisory_lock_and_no_read_ddl(monkeypatch):
    import sqlite3
    from contextlib import contextmanager
    from lib import db as db_mod
    from lib.spend_ledger import PostgresSpendLedger, open_spend_ledger

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    seen_sql: list[str] = []
    lock_params: list[tuple] = []

    class _Cur:
        def __init__(self, cur):
            self._cur = cur
            self.rowcount = cur.rowcount

        def fetchone(self):
            return self._cur.fetchone()

        def fetchall(self):
            return self._cur.fetchall()

    class _FakeConn:
        def executescript(self, script: str):
            sql = script.replace("TIMESTAMPTZ", "TEXT").replace("DOUBLE PRECISION", "REAL")
            seen_sql.append(sql)
            conn.executescript(sql)

        def execute(self, sql: str, params=()):
            seen_sql.append(sql)
            if "pg_advisory_xact_lock" in sql:
                lock_params.append(tuple(params))
                return _Cur(conn.execute("SELECT 1"))
            return _Cur(conn.execute(sql, params))

    @contextmanager
    def _get_conn(*, timeout=None, readonly=False, path=None):
        yield _FakeConn()
        if not readonly:
            conn.commit()

    monkeypatch.setattr(db_mod, "get_conn", _get_conn)
    monkeypatch.setenv("ORG_DB_URL", "postgresql://example/hub")

    led = open_spend_ledger()
    assert isinstance(led, PostgresSpendLedger)
    # Read before any write does NO DDL
    assert led.spent_totals("usd", dt.datetime(2026, 12, 26, 12, 0, tzinfo=BKK)) == (0.0, 0.0)
    assert not any("CREATE TABLE" in s for s in seen_sql)

    now = dt.datetime(2026, 12, 26, 12, 0, tzinfo=BKK)
    sid = led.reserve(
        lane="cmo", provider="fal", unit="usd", reserved_amount=5.0,
        reserved_by="cmo-1", now=now,
    )
    sid_or = led.reserve(
        lane="cmo", provider="openrouter", unit="usd", reserved_amount=2.0,
        reserved_by="cmo-1", now=now,
    )
    assert any("pg_advisory_xact_lock" in s for s in seen_sql)
    # Different providers on the same unit+month MUST take the exact same shared pool lock!
    assert lock_params == [("spend_ledger:usd:2026-12",), ("spend_ledger:usd:2026-12",)]
    led.settle(sid, 3.0)
    led.settle(sid_or, 1.5)
    assert led.get_entry(sid)["settled_amount"] == 3.0
    conn.close()
