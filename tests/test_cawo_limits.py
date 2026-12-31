"""Hard authority limits for CAWO (Q-20261231-1216-4c21 option 1, 5/5).

One test per hard limit, plus positive controls proving non-CAWO roles stay unaffected,
`tools.paseo_clevel` pinning `cawo` to `agy-claude`, and `cxo_mcp_config` enforcing
BASE_SERVERS even under `CXO_EXTRA_MCP`.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib import cawo_policy, spend_gate, spend_ledger  # noqa: E402
from tools import agy_permit, ask_run, paseo_clevel  # noqa: E402


def _load_cxo_mcp_config():
    path = ROOT / "scripts" / "lib" / "cxo_mcp_config.py"
    spec = importlib.util.spec_from_file_location("cxo_mcp_config_cawo_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_limit_1_cannot_spend(tmp_path: Path) -> None:
    with pytest.raises(cawo_policy.CawoSpendRefused):
        cawo_policy.check_spend("cawo")
    with pytest.raises(cawo_policy.CawoSpendRefused):
        cawo_policy.check_spend("cawo-1234abcd")

    # spend_gate refuses CAWO even when enforcement is offline and no ledger exists.
    with pytest.raises(cawo_policy.CawoSpendRefused):
        spend_gate.check_runcard_spend("fal", "usd", 5.0, lane="cawo", env={})
    with pytest.raises(cawo_policy.CawoSpendRefused):
        spend_gate.check_runcard_spend("fal", "usd", 5.0, lane="cto", env={"CXO_ROLE": "cawo"})
    with pytest.raises(cawo_policy.CawoSpendRefused):
        spend_gate.PipeSpendReservation(provider="fal", unit="usd", amount=1.0, lane="cawo", env={}).reserve()

    # spend_ledger refuses reserve and grant recording for CAWO.
    led = spend_ledger.SpendLedger(tmp_path / "spend.sqlite3")
    try:
        with pytest.raises(cawo_policy.CawoSpendRefused):
            led.reserve(lane="cawo", provider="fal", unit="usd", reserved_amount=1.0, reserved_by="cto-1")
        with pytest.raises(cawo_policy.CawoSpendRefused):
            led.record_grant(card_id="Q-1", lane="cawo", unit="usd", amount=10.0)
    finally:
        led.close()

    # agy_permit refuses --spend Run cards, spend_ledger, and broker_revenue for CAWO.
    with pytest.raises(agy_permit.No, match="spend"):
        agy_permit.org_python(["-m", "tools.ask_run", "create", "--spend", "fal:usd:1", "--cmd", "echo ok"], str(ROOT), "cawo")
    with pytest.raises(agy_permit.No, match="spend_ledger"):
        agy_permit.org_python(["-m", "tools.spend_ledger", "status", "--unit", "usd", "--month-cap", "100"], str(ROOT), "cawo")
    with pytest.raises(agy_permit.No, match="broker_revenue"):
        agy_permit.org_python(["tools/broker_revenue.py", "--month", "2026-12"], str(ROOT), "cawo")

    # ask_run refuses payout and slip for CAWO.
    with pytest.raises(agy_permit.No, match="payout"):
        agy_permit.org_python(["-m", "tools.ask_run", "payout", "--help"], str(ROOT), "cawo")
    with pytest.raises(agy_permit.No, match="slip"):
        agy_permit.org_python(["-m", "tools.ask_run", "slip", "--help"], str(ROOT), "cawo")

    # Positive control: CTO/CFO pass check_spend.
    cawo_policy.check_spend("cto")
    cawo_policy.check_spend("cfo")


def test_limit_2_no_ddl_and_no_db_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    for sql in (
        "CREATE TABLE x (id int)",
        "ALTER TABLE tasks ADD COLUMN y int",
        "DROP TABLE spend_entries",
        "TRUNCATE TABLE events",
        "GRANT ALL ON tasks TO public",
        "REVOKE SELECT ON tasks FROM public",
        "/* comment */ create index idx_a on tasks(id)",
    ):
        with pytest.raises(cawo_policy.CawoDdlRefused):
            cawo_policy.check_sql("cawo", sql)

    # Read-only queries are allowed.
    cawo_policy.check_sql("cawo", "SELECT count(*) FROM tasks")
    cawo_policy.check_sql("cawo", "WITH t AS (SELECT 1) SELECT * FROM t")

    # Even CXO_EXTRA_MCP cannot attach supabase / meta-ads-135 / meigen / mooniex-coord.
    mod = _load_cxo_mcp_config()
    assert mod.ROLE_SERVERS["cawo"] == mod.BASE_SERVERS
    monkeypatch.setenv("CXO_EXTRA_MCP", "supabase")
    with pytest.raises(cawo_policy.CawoDdlRefused):
        mod._names_for("cawo")
    monkeypatch.setenv("CXO_EXTRA_MCP", "meta-ads-135")
    with pytest.raises(cawo_policy.CawoSpendRefused):
        mod._names_for("cawo")
    monkeypatch.delenv("CXO_EXTRA_MCP", raising=False)
    assert mod._names_for("cawo") == list(mod.BASE_SERVERS)

    # Positive control: CTO can run DDL checks untouched.
    cawo_policy.check_sql("cto", "CREATE TABLE x (id int)")


def test_limit_3_no_ledger_write(tmp_path: Path) -> None:
    for sql in (
        "INSERT INTO tasks VALUES (1)",
        "UPDATE tasks SET status='done'",
        "DELETE FROM events WHERE id=1",
        "MERGE INTO pm_orders USING x ON true",
        "REPLACE INTO spend_entries VALUES (1)",
    ):
        with pytest.raises(cawo_policy.CawoLedgerWriteRefused):
            cawo_policy.check_sql("cawo", sql)

    for ledger in cawo_policy.CAWO_FORBIDDEN_LEDGERS:
        with pytest.raises(cawo_policy.CawoLedgerWriteRefused):
            cawo_policy.check_ledger_write("cawo", ledger)

    led = spend_ledger.SpendLedger(tmp_path / "spend.sqlite3")
    try:
        sid = led.reserve(lane="cto", provider="fal", unit="usd", reserved_amount=1.0, reserved_by="cto-1")
        with pytest.raises(cawo_policy.CawoLedgerWriteRefused):
            led.grade_result(sid, result="used", set_by="cawo-1234")
        with pytest.raises(cawo_policy.CawoLedgerWriteRefused):
            led.settle_orphan(sid, 0.5, reason="test", set_by="cawo-1234")
    finally:
        led.close()

    with pytest.raises(agy_permit.No, match="routine_registry"):
        agy_permit.org_python(["-m", "tools.routine_registry", "upsert", "x"], str(ROOT), "cawo")
    with pytest.raises(agy_permit.No, match="cos_checkpoint"):
        agy_permit.org_python(["-m", "tools.cos_checkpoint", "add", "x"], str(ROOT), "cawo")

    cawo_policy.check_ledger_write("cto", "tasks")


def test_limit_4_never_gates_daily_clips_or_merges() -> None:
    for surf in ("daily_clip", "tiktok_post", "bl_flow_manager", "g2_queue", "video_qc", "script_preflight", "pr_merge", "merge_task"):
        with pytest.raises(cawo_policy.CawoGateRefused):
            cawo_policy.check_synchronous_gate("cawo", surf)
        cawo_policy.check_synchronous_gate("cmo", surf)

    for tool in ("g2_queue", "tiktok_post", "bl_flow_manager", "merge_task"):
        with pytest.raises(agy_permit.No, match="daily clips or PR merges"):
            agy_permit.org_python(["-m", f"tools.{tool}", "status"], str(ROOT), "cawo")


def test_limit_5_no_overlap_with_cos_or_cfo() -> None:
    for dom in ("skills", "pm", "care", "money", "budget", "grant", "payout", "slip", "invoice", "broker_revenue"):
        with pytest.raises(cawo_policy.CawoScopeRefused):
            cawo_policy.check_domain_write("cawo", dom)
        cawo_policy.check_domain_write("coo" if dom in ("skills", "pm", "care") else "cfo", dom)

    for tool in ("pm_pipe", "care_approved_reply", "line_group_post", "lead_magnet_bind"):
        with pytest.raises(agy_permit.No):
            agy_permit.org_python(["-m", f"tools.{tool}", "list"], str(ROOT), "cawo")


def test_ask_run_slip_refuses_cawo_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CXO_ROLE", "cawo")
    args = type("Args", (), {"id": "Q-20261231-0000-0000", "out": str(tmp_path / "slip.png"), "json": False})()
    with pytest.raises(ask_run.Refused, match="CFO"):
        ask_run.cmd_slip(args)


def test_paseo_clevel_pins_cawo_to_agy_claude(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert paseo_clevel.AGY_CLAUDE["provider"] == "antigravity"
    assert paseo_clevel.AGY_CLAUDE["model"].startswith("claude-")
    assert "cawo" in paseo_clevel.ROLES

    with pytest.raises(paseo_clevel.Refused, match="agy-claude"):
        paseo_clevel.start("cawo", locks_dir=tmp_path, codex=True)

    captured: dict = {}
    monkeypatch.setattr(paseo_clevel.paseo_ph, "config_problem", lambda: None)
    monkeypatch.setattr(paseo_clevel.paseo_ph, "_run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "[]"})())
    monkeypatch.setattr(paseo_clevel, "refusal", lambda *a, **k: None)
    monkeypatch.setattr(paseo_clevel, "own_room", lambda title: "ws-cawo")

    def _fake_launch(sid, **kwargs):
        captured.update(kwargs)
        return "agent-cawo-1"

    monkeypatch.setattr(paseo_clevel.paseo_ph, "launch", _fake_launch)
    out = paseo_clevel.start("cawo", locks_dir=tmp_path)
    assert out["paseo_agent"] == "agent-cawo-1"
    assert captured["provider"] == "antigravity"
    assert captured["model"] == paseo_clevel.AGY_CLAUDE["model"]
    assert captured["effort"] == "medium"
