"""Offline unit tests for tools/mac_clamshell_guard.py (#113 Option C)."""
from __future__ import annotations

from pathlib import Path
import signal
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import mac_clamshell_guard as mcg  # noqa: E402


def _cfg() -> dict:
    return mcg.load_config(ROOT / "config" / "mac-clamshell-guard.yaml")


def test_config_loads_expected_defaults() -> None:
    cfg = _cfg()
    assert cfg["poll_interval_s"] == 10
    assert cfg["min_battery_pct"] == 20
    assert cfg["serious_sustained_ticks"] == 3
    assert cfg["critical_sustained_ticks"] == 1
    assert cfg["serious_cooldown_s"] == 900
    assert cfg["critical_cooldown_s"] == 1800
    assert cfg["recovery_nominal_ticks"] == 3
    assert cfg["log_path"] == "/var/log/org-mac-clamshell.log"


def test_parsers_cover_pmset_ioreg_and_thermal() -> None:
    ac_ps = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t85%; charging; 0:45 remaining present: true\n"
    batt_ps = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t18%; discharging; 0:30 remaining present: true\n"
    assert mcg.parse_pmset_ps(ac_ps) == (True, 85)
    assert mcg.parse_pmset_ps(batt_ps) == (False, 18)

    assert mcg.parse_pmset_disablesleep(" SleepDisabled\t\t1\n") == 1
    assert mcg.parse_pmset_disablesleep(" disablesleep 0\n") == 0
    assert mcg.parse_pmset_disablesleep(" sleep 1\n") is None

    assert mcg.parse_ioreg_clamshell('    "AppleClamshellState" = Yes\n') is True
    assert mcg.parse_ioreg_clamshell('    "AppleClamshellState" = No\n') is False

    for lvl in ("Nominal", "Fair", "Serious", "Critical"):
        assert mcg.parse_powermetrics_thermal(f"*** Thermal pressure ***\nCurrent pressure level: {lvl}\n") == lvl

    assert mcg.parse_pmset_therm("CPU_Speed_Limit = 100") == "Nominal"
    assert mcg.parse_pmset_therm("CPU_Speed_Limit = 85") == "Fair"
    assert mcg.parse_pmset_therm("CPU_Speed_Limit = 60") == "Serious"
    assert mcg.parse_pmset_therm("CPU_Speed_Limit = 40") == "Critical"


def test_zero_redundant_pmset_writes_when_unchanged() -> None:
    cfg = _cfg()
    st = mcg.GuardState()
    actions, ev = mcg.step(mcg.Snapshot(True, 90, True, 1, "Nominal"), st, cfg, 100.0)
    assert actions == []
    assert ev == "AC_LID_CLOSED_AWAKE"

    actions_open, ev_open = mcg.step(mcg.Snapshot(True, 90, False, 0, "Nominal"), st, cfg, 110.0)
    assert actions_open == []
    assert ev_open == "AC_LID_OPEN_DEFAULT"


def test_unplug_and_low_battery_force_sleep_once() -> None:
    cfg = _cfg()
    st = mcg.GuardState()
    # Unplug while lid closed with disablesleep=1
    a1, e1 = mcg.step(mcg.Snapshot(False, 75, True, 1, "Nominal"), st, cfg, 100.0)
    assert e1 == "POWER_SAFE:ON_BATTERY"
    assert a1 == [("pmset", "-a", "disablesleep", "0"), ("pmset", "sleepnow")]
    # Next tick still unplugged -> no duplicate pmset sleepnow or disablesleep write
    a2, _ = mcg.step(mcg.Snapshot(False, 74, True, 0, "Nominal"), st, cfg, 110.0)
    assert a2 == []

    # Low battery on AC (< 20%) forces sleep safely
    st2 = mcg.GuardState()
    a3, e3 = mcg.step(mcg.Snapshot(True, 19, True, 1, "Nominal"), st2, cfg, 200.0)
    assert e3 == "POWER_SAFE:LOW_BATT"
    assert a3 == [("pmset", "-a", "disablesleep", "0"), ("pmset", "sleepnow")]


def test_serious_3_tick_trip_cooldown_and_nominal_recovery_hysteresis() -> None:
    cfg = _cfg()
    st = mcg.GuardState()
    # 2 ticks of Serious -> no trip yet
    assert mcg.step(mcg.Snapshot(True, 90, True, 1, "Serious"), st, cfg, 100.0)[0] == []
    assert mcg.step(mcg.Snapshot(True, 90, True, 1, "Serious"), st, cfg, 110.0)[0] == []
    # 3rd tick -> THERMAL_TRIP:SERIOUS, cooldown = 900s
    a3, e3 = mcg.step(mcg.Snapshot(True, 90, True, 1, "Serious"), st, cfg, 120.0)
    assert e3 == "THERMAL_TRIP:SERIOUS"
    assert a3 == [("pmset", "-a", "disablesleep", "0"), ("pmset", "sleepnow")]
    assert st.cooldown_until == 1020.0

    # Nominal ticks during cooldown do NOT advance recovery
    for t in (200.0, 500.0, 1019.0):
        a, ev = mcg.step(mcg.Snapshot(True, 90, True, 0, "Nominal"), st, cfg, t)
        assert ev == "THERMAL_COOLDOWN"
        assert a == []
        assert st.nominal_ticks == 0

    # After cooldown expires: need 3 consecutive Nominal ticks before re-enabling disablesleep 1
    a_r1, e_r1 = mcg.step(mcg.Snapshot(True, 90, True, 0, "Nominal"), st, cfg, 1020.0)
    assert e_r1 == "THERMAL_WAIT_NOMINAL" and a_r1 == []
    a_r2, e_r2 = mcg.step(mcg.Snapshot(True, 90, True, 0, "Nominal"), st, cfg, 1030.0)
    assert e_r2 == "THERMAL_WAIT_NOMINAL" and a_r2 == []
    a_r3, e_r3 = mcg.step(mcg.Snapshot(True, 90, True, 0, "Nominal"), st, cfg, 1040.0)
    assert e_r3 == "THERMAL_RECOVER"
    assert a_r3 == [("pmset", "-a", "disablesleep", "1")]
    assert st.cooldown_until == 0.0


def test_critical_trips_immediately_with_30m_cooldown() -> None:
    cfg = _cfg()
    st = mcg.GuardState()
    actions, ev = mcg.step(mcg.Snapshot(True, 95, True, 1, "Critical"), st, cfg, 500.0)
    assert ev == "THERMAL_TRIP:CRITICAL"
    assert actions == [("pmset", "-a", "disablesleep", "0"), ("pmset", "sleepnow")]
    assert st.cooldown_until == 2300.0


def test_sigterm_handler_resets_disablesleep_0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    handlers: dict[int, object] = {}

    monkeypatch.setattr(mcg.signal, "signal", lambda s, fn: handlers.__setitem__(s, fn))
    monkeypatch.setattr(mcg.atexit, "register", lambda _fn: None)
    log_file = tmp_path / "clamshell.log"
    mcg._install_reset_handlers(str(log_file), runner=lambda cmd: (calls.append(cmd) or (0, "")))

    sigterm_fn = handlers[signal.SIGTERM]
    with pytest.raises(SystemExit):
        sigterm_fn(signal.SIGTERM, None)
    assert calls == [("pmset", "-a", "disablesleep", "0")]


def test_simulate_cli_exits_zero_with_zero_real_pmset_calls(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        mcg.subprocess,
        "run",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError(f"Unexpected subprocess call: {a}")),
    )
    rc = mcg.main(["simulate"])
    assert rc == 0
    out = capsys.readouterr().out
    for name in ("ac_lid_closed", "unplug_on_battery", "reboot_reset", "thermal_serious_and_critical_trip"):
        assert name in out
    cfg_path = str(ROOT / "config" / "mac-clamshell-guard.yaml")
    assert mcg.main(["simulate", "--config", cfg_path]) == 0
    assert mcg.main(["--config", cfg_path, "simulate"]) == 0
