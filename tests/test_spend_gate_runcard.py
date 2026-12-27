"""Offline unit tests for lib/spend_gate.py, tools/ask_run.py budget wiring, and PipeSpendReservation."""
from __future__ import annotations

import datetime as dt
import pytest
from pathlib import Path

from lib import spend_gate
from lib.spend_ledger import BKK, SpendLedger
from tools import ask_run


BANNED_CHARS = ("\u2014", "\u2013", "\u2026", "\u00b7", "\u2018", "\u2019", "\u201c", "\u201d", "\u2192", "\u2190")


def _write_cfg(tmp_path: Path, *, enabled: bool = True, refuse_third_redo: bool = False, usd_cap: float = 80.0) -> Path:
    cfg = tmp_path / "spend-budgets.yaml"
    cfg.write_text(
        f"""
spend_control:
  enabled: {"true" if enabled else "false"}
  refuse_third_redo: {"true" if refuse_third_redo else "false"}
pools:
  usd:
    month_cap: {usd_cap}
  flow_credits:
    month_cap: 25000.0
  elevenlabs_chars:
    month_cap: 40000.0
  colab_cu:
    month_cap: 100.0
""",
        encoding="utf-8",
    )
    return cfg


def test_pool_mapping_and_budget_line_formatting_zero_banned_chars() -> None:
    assert spend_gate.resolve_pool("fal", "usd") == "usd"
    assert spend_gate.resolve_pool("google-flow", "credits") == "flow_credits"
    assert spend_gate.resolve_pool("flow", "credits") == "flow_credits"
    assert spend_gate.resolve_pool("elevenlabs", "credits") == "elevenlabs_chars"
    assert spend_gate.resolve_pool("colab", "credits") == "colab_cu"
    assert spend_gate.resolve_pool("google-colab", "credits") == "colab_cu"
    assert spend_gate.resolve_pool("unknown", "credits") is None

    now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=BKK)
    with SpendLedger(":memory:") as led:
        sid = led.reserve(
            lane="cmo", provider="fal", unit="usd",
            reserved_amount=5.0, reserved_by="cmo-test", now=now,
        )
        led.settle(sid, 4.0, now=now)
        line = spend_gate.format_budget_line("usd", led.allowance("usd", 80.0, now=now))
        assert "USD" in line
        assert "4.00/80.00 USD" in line
        assert len(line) <= 180
        assert not any(ch in line for ch in BANNED_CHARS)

        flow_line = spend_gate.format_budget_line("flow_credits", led.allowance("flow_credits", 25000.0, now=now))
        assert "credits" in flow_line and len(flow_line) <= 180
        assert not any(ch in flow_line for ch in BANNED_CHARS)

        el_line = spend_gate.format_budget_line("elevenlabs_chars", led.allowance("elevenlabs_chars", 40000.0, now=now))
        assert "chars" in el_line and len(el_line) <= 180
        assert not any(ch in el_line for ch in BANNED_CHARS)

        cu_line = spend_gate.format_budget_line("colab_cu", led.allowance("colab_cu", 100.0, now=now))
        assert "CU" in cu_line and len(cu_line) <= 180
        assert not any(ch in cu_line for ch in BANNED_CHARS)


def test_stdlib_yaml_fallback_matches_real_config() -> None:
    real_cfg = Path(__file__).resolve().parents[1] / "config" / "spend-budgets.yaml"
    parsed = spend_gate._parse_yaml_fallback(real_cfg.read_text(encoding="utf-8"))
    assert parsed["spend_control"]["enabled"] is True
    assert parsed["spend_control"]["refuse_third_redo"] is True
    assert parsed["pools"]["usd"]["month_cap"] == 80.0
    assert parsed["pools"]["flow_credits"]["month_cap"] == 25000.0
    assert parsed["pools"]["elevenlabs_chars"]["month_cap"] == 40000.0
    # Opened per approved job and closed again, so compare with the file instead of a fixed number.
    yaml = pytest.importorskip("yaml")
    real = yaml.safe_load(real_cfg.read_text(encoding="utf-8"))
    assert parsed["pools"]["colab_cu"]["month_cap"] == real["pools"]["colab_cu"]["month_cap"]


def test_ask_run_build_spend_injects_live_budget_and_prepends_user_budget(tmp_path: Path) -> None:
    assert ask_run._SPEND_BUDGET_MAX == 300
    cfg = _write_cfg(tmp_path, enabled=False)
    now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=BKK)
    with SpendLedger(":memory:") as led:
        sid = led.reserve(
            lane="cmo", provider="fal", unit="usd",
            reserved_amount=1.0, reserved_by="cmo-1", now=now,
        )
        led.settle(sid, 1.0, now=now)

        kind1, label1 = ask_run.build_spend(
            {"provider": "fal", "unit": "usd", "estimate": 0.5, "cap": 1.0,
             "how": "10 clips", "balance_after": 10.0},
            None,
            "python3 tools/fal_tts.py --job /opt/MoonieXHQ/Work/j.json --max-usd 1",
            now=now,
            lane="cmo",
            spend_ledger=led,
            spend_config_path=cfg,
        )
        assert kind1 == "spend"
        assert "1.00/80.00 USD" in label1["budget"]
        assert "งบวันนี้เหลือ" in label1["budget"]

        _k2, label2 = ask_run.build_spend(
            {"provider": "fal", "unit": "usd", "estimate": 0.5, "cap": 1.0,
             "how": "10 clips", "balance_after": 10.0, "budget": "EP82"},
            None,
            "python3 tools/fal_tts.py --job /opt/MoonieXHQ/Work/j.json --max-usd 1",
            now=now,
            lane="cmo",
            spend_ledger=led,
            spend_config_path=cfg,
        )
        assert label2["budget"].endswith("| EP82")
        assert "1.00/80.00 USD" in label2["budget"]


def test_spend_over_month_cap_refused(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path, enabled=True, usd_cap=80.0)
    now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=BKK)
    with SpendLedger(":memory:") as led:
        sid = led.reserve(
            lane="cmo", provider="fal", unit="usd",
            reserved_amount=78.0, reserved_by="cmo-1", now=now,
        )
        led.settle(sid, 78.0, now=now)

        with pytest.raises(ask_run.Refused, match="spend_over_month_cap"):
            ask_run.build_spend(
                {"provider": "fal", "unit": "usd", "estimate": 2.0, "cap": 5.0,
                 "how": "big job", "balance_after": 10.0},
                None,
                "python3 tools/fal_tts.py --job /opt/MoonieXHQ/Work/j.json --max-usd 5",
                now=now,
                lane="cmo",
                spend_ledger=led,
                spend_config_path=cfg,
            )


def test_spend_needs_grant_card_refusal_and_pass_with_grant_or_recorded_grant(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path, enabled=True, usd_cap=80.0)
    # Day 1 of 31-day month: daily_base ~ 2.58 USD, month_room = 80.0 USD.
    now = dt.datetime(2026, 12, 1, 12, 0, tzinfo=BKK)
    with SpendLedger(":memory:") as led:
        # 1. No grant -> refused with spend_needs_grant_card
        with pytest.raises(ask_run.Refused, match="spend_needs_grant_card"):
            ask_run.build_spend(
                {"provider": "fal", "unit": "usd", "estimate": 5.0, "cap": 10.0,
                 "how": "launch batch", "balance_after": 20.0},
                None,
                "python3 tools/fal_tts.py --job /opt/MoonieXHQ/Work/j.json --max-usd 10",
                now=now,
                lane="cmo",
                spend_ledger=led,
                spend_config_path=cfg,
            )

        # 2. Valid red grant card passed directly via --grant-card -> allowed
        def fake_fetch(cid: str) -> dict:
            return {
                "id": cid,
                "status": "approved",
                "risk": "red",
                "template": "grant",
                "lane": "cmo",
                "fields": {"can_do": "grant 10 usd for lane=cmo scope=day"},
            }

        kind, label = ask_run.build_spend(
            {"provider": "fal", "unit": "usd", "estimate": 5.0, "cap": 10.0,
             "how": "launch batch", "balance_after": 20.0},
            None,
            "python3 tools/fal_tts.py --job /opt/MoonieXHQ/Work/j.json --max-usd 10",
            now=now,
            lane="cmo",
            grant_card_id="RUN-20261226-1000-ab12",
            spend_ledger=led,
            spend_config_path=cfg,
            card_fetcher=fake_fetch,
        )
        assert kind == "spend" and "budget" in label

        # 3. Active day/week grant recorded in spend_grants -> allowed without --grant-card
        led.record_grant(
            card_id="RUN-20261226-1001-cd34",
            lane="cmo",
            unit="usd",
            amount=10.0,
            scope="day",
            granted_at=now,
        )
        kind2, _label2 = ask_run.build_spend(
            {"provider": "fal", "unit": "usd", "estimate": 5.0, "cap": 10.0,
             "how": "launch batch", "balance_after": 20.0},
            None,
            "python3 tools/fal_tts.py --job /opt/MoonieXHQ/Work/j.json --max-usd 10",
            now=now,
            lane="cmo",
            spend_ledger=led,
            spend_config_path=cfg,
        )
        assert kind2 == "spend"


def test_pipe_spend_reservation_lifecycle_and_third_redo_refusal(tmp_path: Path) -> None:
    # Disabled + no ledger -> pure no-op
    cfg_off = _write_cfg(tmp_path, enabled=False)
    noop = spend_gate.PipeSpendReservation(
        provider="fal", unit="usd", amount=0.5, config_path=cfg_off, env={},
    )
    assert noop.reserve() is None
    noop.settle(0.4)
    noop.release()

    # Enabled -> reserve / settle / release lifecycle
    cfg_on = _write_cfg(tmp_path, enabled=True, refuse_third_redo=True, usd_cap=80.0)
    now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=BKK)
    with SpendLedger(":memory:") as led:
        r1 = spend_gate.PipeSpendReservation(
            provider="fal", unit="usd", amount=1.0, reserved_by="cmo-maker",
            lane="cmo", ledger=led, config_path=cfg_on, now=now,
        )
        sid1 = r1.reserve()
        assert sid1 is not None
        assert led.get_entry(sid1)["status"] == "reserved"
        r1.settle(0.65)
        e1 = led.get_entry(sid1)
        assert e1["status"] == "settled"
        assert e1["settled_amount"] == pytest.approx(0.65)

        r2 = spend_gate.PipeSpendReservation(
            provider="fal", unit="usd", amount=1.0, reserved_by="cmo-maker",
            lane="cmo", ledger=led, config_path=cfg_on, now=now,
        )
        sid2 = r2.reserve()
        assert sid2 is not None
        r2.release()
        e2 = led.get_entry(sid2)
        assert e2["status"] == "released"
        assert e2["settled_amount"] == 0.0

        # Third-redo refusal after 2 prior rejected attempts in same redo_of chain
        led.grade_result(sid1, result="rejected", set_by="cmo-reviewer", cause="prompt", now=now)
        sid_retry = led.reserve(
            lane="cmo", provider="fal", unit="usd",
            reserved_amount=0.5, reserved_by="cmo-maker", redo_of=sid1, now=now,
        )
        led.settle(sid_retry, 0.5, now=now)
        led.grade_result(sid_retry, result="rejected", set_by="cmo-reviewer", cause="model_limit", now=now)

        r3 = spend_gate.PipeSpendReservation(
            provider="fal", unit="usd", amount=0.5, reserved_by="cmo-maker",
            lane="cmo", redo_of=sid_retry, ledger=led, config_path=cfg_on, now=now,
        )
        with pytest.raises(spend_gate.SpendGateRefused, match="third attempt refused"):
            r3.reserve()


def test_ask_run_create_parser_accepts_grant_card_flag() -> None:
    parser = ask_run._parser()
    args = parser.parse_args([
        "create", "--host", "contabo", "--why", "test",
        "--command", "python3 tools/fal_tts.py --job /opt/MoonieXHQ/Work/j.json --max-usd 1",
        "--spend-provider", "fal", "--spend-unit", "usd",
        "--spend-estimate", "0.5", "--spend-cap", "1",
        "--spend-how", "test", "--grant-card", "RUN-20261226-1000-abcd",
    ])
    assert args.grant_card == "RUN-20261226-1000-abcd"


def test_grant_card_expired_refused(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path, enabled=True, usd_cap=80.0)
    now = dt.datetime(2026, 12, 2, 12, 0, tzinfo=BKK)
    yesterday = dt.datetime(2026, 12, 1, 20, 0, tzinfo=BKK)

    def expired_fetch(cid: str) -> dict:
        return {
            "id": cid,
            "status": "approved",
            "risk": "red",
            "template": "grant",
            "lane": "cmo",
            "approved_at": yesterday.isoformat(),
            "fields": {"can_do": "grant 10 usd for lane=cmo scope=day"},
        }

    with SpendLedger(":memory:") as led:
        with pytest.raises(spend_gate.SpendGateRefused, match="spend_grant_expired"):
            spend_gate.check_runcard_spend(
                "fal", "usd", 10.0,
                grant_card_id="RUN-20261201-2000-ex01",
                lane="cmo",
                ledger=led,
                config_path=cfg,
                now=now,
                card_fetcher=expired_fetch,
            )


def test_grant_card_records_approved_amount_and_blocks_replay_when_exhausted(tmp_path: Path) -> None:
    cfg = _write_cfg(tmp_path, enabled=True, usd_cap=80.0)
    now = dt.datetime(2026, 12, 1, 12, 0, tzinfo=BKK)

    def grant_fetch(cid: str) -> dict:
        return {
            "id": cid,
            "status": "approved",
            "risk": "red",
            "template": "grant",
            "lane": "cmo",
            "approved_at": now.isoformat(),
            "fields": {"can_do": "grant 10 usd for lane=cmo scope=day"},
        }

    with SpendLedger(":memory:") as led:
        # Request 6.0 USD against a 10.0 USD grant -> records 10.0, not 6.0!
        line = spend_gate.check_runcard_spend(
            "fal", "usd", 6.0,
            grant_card_id="RUN-20261201-1200-gr10",
            lane="cmo",
            ledger=led,
            config_path=cfg,
            now=now,
            card_fetcher=grant_fetch,
        )
        assert line is not None and "งบวันนี้เหลือ" in line
        day_g, _week_g = led.active_grants("usd", now, lane="cmo")
        assert day_g == pytest.approx(10.0)

        # Spend 10.0 USD consuming the grant + daily base room down to ~2.58 left.
        sid = led.reserve(
            lane="cmo", provider="fal", unit="usd",
            reserved_amount=10.0, reserved_by="cmo-maker", now=now,
        )
        led.settle(sid, 10.0, now=now)

        # Replaying the same grant card for another 6.0 USD must fail closed with spend_grant_exhausted.
        with pytest.raises(spend_gate.SpendGateRefused, match="spend_grant_exhausted"):
            spend_gate.check_runcard_spend(
                "fal", "usd", 6.0,
                grant_card_id="RUN-20261201-1200-gr10",
                lane="cmo",
                ledger=led,
                config_path=cfg,
                now=now,
                card_fetcher=grant_fetch,
            )


def test_flow_shoot_card_releases_on_early_exit_and_clamps_negative_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools import flow_shoot_card

    sheet = tmp_path / "sheet.md"
    sheet.write_text("https://flow.google.com/project/abc-123\n", encoding="utf-8")
    ledger_tsv = tmp_path / "ledger.tsv"
    ledger_tsv.write_text("id\tstatus\tfile\tsha256\n", encoding="utf-8")
    live_ledger = tmp_path / "credit-ledger.jsonl"
    live_ledger.write_text("", encoding="utf-8")
    dest = tmp_path / "out"

    events: list[tuple[str, float | None]] = []

    class _FakeRes:
        def __init__(self, **_kw):
            pass

        def reserve(self):
            events.append(("reserve", None))
            return "sp-fake"

        def settle(self, actual):
            events.append(("settle", actual))

        def release(self):
            events.append(("release", None))

    monkeypatch.setattr(spend_gate, "PipeSpendReservation", _FakeRes)

    class _CrashRunner:
        def call(self, verb, **_kw):
            if verb == "lock":
                return True
            if verb == "balance":
                return 500
            if verb == "put":
                return flow_shoot_card.digest(_import_b64decode(_kw["data"]))
            if verb == "run":
                return 0
            if verb == "list":
                raise RuntimeError("mid-run list failed")
            return 0

        def kill(self, _folder):
            pass

        def close(self):
            pass

    def _import_b64decode(s):
        import base64
        return base64.b64decode(s)

    argv = [
        "--max-credits", "50",
        "--sheet", str(sheet),
        "--ledger", str(ledger_tsv),
        "--dest", str(dest),
        "--channel", "BL",
        "--purpose", "test",
        "--task", "t-1",
        "--who", "cmo-test",
    ]
    with pytest.raises(RuntimeError, match="mid-run list failed"):
        flow_shoot_card.main(argv, runner=_CrashRunner(), live_path=live_ledger)
    assert events == [("reserve", None), ("release", None)]

    # Negative estimate -> clamped to 0 before settle(0)
    events.clear()

    class _NegRunner(_CrashRunner):
        def call(self, verb, **_kw):
            if verb == "list":
                return []
            if verb == "balance":
                return 500 if not hasattr(self, "_b") else (setattr(self, "_b", True) or None)
            if verb == "estimate":
                return -15
            return super().call(verb, **_kw)

    rc = flow_shoot_card.main(argv, runner=_NegRunner(), live_path=live_ledger)
    assert rc == 0
    assert events == [("reserve", None), ("settle", 0)]


def test_spend_guard_yaml_cfo_monthly_caps() -> None:
    import yaml
    cfg_path = Path(__file__).resolve().parents[1] / "config" / "spend_guard.yaml"
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert data["providers"]["openrouter"]["monthly_cap_usd"] == 35.0
    assert data["providers"]["fal"]["monthly_cap_usd"] == 60.0


def test_org_flags_and_org_python_rpc_bridge(tmp_path: Path) -> None:
    import sys

    cfg = _write_cfg(tmp_path, enabled=False, refuse_third_redo=False)
    flags = tmp_path / "org-flags"
    flags.mkdir()
    assert spend_gate.load_policy(cfg, flags_dir=flags).enabled is False

    (flags / "ORG_SPEND_GATE_ON").write_text("1\n", encoding="utf-8")
    (flags / "ORG_SPEND_REFUSE_THIRD_REDO").write_text("1\n", encoding="utf-8")
    pol = spend_gate.load_policy(cfg, flags_dir=flags)
    assert pol.enabled is True
    assert pol.refuse_third_redo is True

    # Verify _OrgPythonLedgerProxy round-trips allowance/reserve/settle/release + SpendRuleError
    db_file = tmp_path / "bridge.sqlite3"
    fake_org_py = tmp_path / "fake-org-python.sh"
    repo_root = Path(__file__).resolve().parents[1]
    fake_org_py.write_text(
        f'#!/usr/bin/env bash\n'
        f'export PYTHONPATH="{repo_root}"\n'
        f'export _SPEND_GATE_TEST_DB_PATH="{db_file}"\n'
        f'exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    fake_org_py.chmod(0o755)

    now = dt.datetime(2026, 12, 10, 12, 0, tzinfo=BKK)
    proxy = spend_gate._OrgPythonLedgerProxy(org_python_sh=fake_org_py)
    sid = proxy.reserve(
        lane="cmo",
        provider="fal",
        unit="usd",
        reserved_amount=2.0,
        reserved_by="cmo-bridge",
        now=now,
        month_cap=80.0,
        enforce_budget=True,
        refuse_third_redo=True,
    )
    assert sid
    proxy.settle(sid, 1.5, now=now)
    snap = proxy.allowance("usd", 80.0, now=now, lane="cmo")
    assert snap.spent_month == pytest.approx(1.5)

    from lib.spend_ledger import SpendRuleError
    with pytest.raises(SpendRuleError):
        proxy.reserve(
            lane="cmo",
            provider="fal",
            unit="usd",
            reserved_amount=95.0,
            reserved_by="cmo-bridge",
            now=now,
            month_cap=80.0,
            enforce_budget=True,
            refuse_third_redo=True,
        )


def test_shared_config_turns_the_gate_on_for_every_host(tmp_path):
    from lib import spend_gate

    policy = spend_gate.load_policy(env={}, flags_dir=tmp_path)
    assert policy.enabled and policy.refuse_third_redo


def test_ledger_bridge_uses_the_host_checkout_from_a_run_card_tree(tmp_path, monkeypatch):
    # A --script card's temp tree holds no .sh file, so every paid call was refused (spend_ledger_unavailable).
    import subprocess

    live = tmp_path / "live"
    (live / "scripts" / "hub").mkdir(parents=True)
    (live / "scripts" / "hub" / "org-python.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(spend_gate, "ROOT", tmp_path / "tree")
    monkeypatch.setattr(spend_gate, "LIVE_CHECKOUTS", (tmp_path / "absent", live))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "tree"))
    seen = {}

    def fake_run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, stdout='{"ok": true, "result": "sp-1"}', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert spend_gate._OrgPythonLedgerProxy().reserve(lane="coo") == "sp-1"
    assert seen["argv"][1] == str(live / "scripts" / "hub" / "org-python.sh")
    assert seen["cwd"] == live
    assert "PYTHONPATH" not in seen["env"]

    monkeypatch.setattr(spend_gate, "LIVE_CHECKOUTS", (tmp_path / "absent",))
    assert spend_gate.org_checkout_root() is None
