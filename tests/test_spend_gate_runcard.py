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
    assert parsed["spend_control"]["enabled"] is False
    assert parsed["spend_control"]["refuse_third_redo"] is False
    assert parsed["pools"]["usd"]["month_cap"] == 80.0
    assert parsed["pools"]["flow_credits"]["month_cap"] == 25000.0
    assert parsed["pools"]["elevenlabs_chars"]["month_cap"] == 40000.0
    assert parsed["pools"]["colab_cu"]["month_cap"] == 0.0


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
