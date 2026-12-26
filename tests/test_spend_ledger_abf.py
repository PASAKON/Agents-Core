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

        # Grant active inside Dec, expired on Jan 1
        led.record_grant(card_id="RUN-20261210-0001-abcd", lane="cmo", unit="usd", amount=10.0, granted_at=now)
        mg, _wg = led.active_grants("usd", now, lane="cmo")
        assert mg == 10.0
        jan1 = dt.datetime(2027, 1, 1, 0, 1, tzinfo=BKK)
        assert led.active_grants("usd", jan1, lane="cmo") == (0.0, 0.0)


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


def test_grant_prepare_and_record_cli(tmp_path: Path, capsys):
    db = tmp_path / "ledger.sqlite3"
    assert cli.main(["--db", str(db), "grant-prepare", "--lane", "cmo", "--unit", "usd", "--amount", "10", "--why", "extra shoot"]) == 0
    prep = json.loads(capsys.readouterr().out)
    assert "--template" in prep["argv"] and "grant" in prep["argv"]
    assert cli.main([
        "--db", str(db), "grant-record", "--card-id", "RUN-20261226-0002-beef",
        "--lane", "cmo", "--unit", "usd", "--amount", "10", "--expires-end-of-month",
    ]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["card_id"] == "RUN-20261226-0002-beef"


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
