#!/usr/bin/env python3
"""Mac lid-closed AC-only watcher + Apple Silicon thermal guard (#113 Option C).

Pure stdlib daemon: keeps Mac awake lid-closed ONLY on AC, battery >= min_battery_pct,
and safe thermal pressure. Always resets disablesleep 0 on exit/signal/boot.
"""
from __future__ import annotations

import argparse
import atexit
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "mac-clamshell-guard.yaml"
_INT_KEYS = (
    "poll_interval_s", "min_battery_pct", "serious_sustained_ticks",
    "critical_sustained_ticks", "serious_cooldown_s", "critical_cooldown_s",
    "recovery_nominal_ticks",
)
_PRESSURE_RE = re.compile(r"Current pressure level:\s*(Nominal|Fair|Serious|Critical)", re.I)
_CLAMSHELL_RE = re.compile(r'"AppleClamshellState"\s*=\s*(Yes|No)', re.I)
_DISABLESLEEP_RE = re.compile(r"\b(?:SleepDisabled|disablesleep)\s+([01])\b", re.I)
_BATTERY_RE = re.compile(r"(\d{1,3})%")
_CPU_LIMIT_RE = re.compile(r"CPU_Speed_Limit\s*=\s*(\d+)", re.I)


def load_config(path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    cfg: dict[str, Any] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        key, val = k.strip(), v.strip().strip('"').strip("'")
        cfg[key] = int(val) if key in _INT_KEYS else val
    for key in (*_INT_KEYS, "log_path"):
        if key not in cfg:
            raise ValueError(f"missing config key: {key}")
    if cfg["poll_interval_s"] < 1 or not (0 <= cfg["min_battery_pct"] <= 100):
        raise ValueError("invalid poll_interval_s or min_battery_pct")
    return cfg


def parse_pmset_ps(text: str) -> tuple[bool, int | None]:
    first = (text or "").splitlines()[0] if (text or "").strip() else ""
    m = _BATTERY_RE.search(text or "")
    return ("ac power" in first.lower()), (int(m.group(1)) if m else None)


def parse_pmset_disablesleep(text: str) -> int | None:
    m = _DISABLESLEEP_RE.search(text or "")
    return int(m.group(1)) if m else None


def parse_ioreg_clamshell(text: str) -> bool:
    m = _CLAMSHELL_RE.search(text or "")
    return bool(m and m.group(1).lower() == "yes")


def parse_powermetrics_thermal(text: str) -> str | None:
    m = _PRESSURE_RE.search(text or "")
    return m.group(1).capitalize() if m else None


def parse_pmset_therm(text: str) -> str | None:
    m = _PRESSURE_RE.search(text or "")
    if m:
        return m.group(1).capitalize()
    sp = _CPU_LIMIT_RE.search(text or "")
    if not sp:
        return None
    lim = int(sp.group(1))
    return "Critical" if lim < 50 else "Serious" if lim < 75 else "Fair" if lim < 95 else "Nominal"


@dataclass
class Snapshot:
    on_ac: bool
    battery_pct: int | None
    lid_closed: bool
    disablesleep: int | None
    pressure: str | None


@dataclass
class GuardState:
    serious_ticks: int = 0
    critical_ticks: int = 0
    nominal_ticks: int = 0
    cooldown_until: float = 0.0
    sleepnow_sent_for_lid: bool = False


def _set_ds(target: int, cur: int | None, actions: list[tuple[str, ...]]) -> None:
    if cur != target:
        actions.append(("pmset", "-a", "disablesleep", str(target)))


def _sleep_once(snap: Snapshot, st: GuardState, actions: list[tuple[str, ...]]) -> None:
    if snap.lid_closed and not st.sleepnow_sent_for_lid:
        actions.append(("pmset", "sleepnow"))
        st.sleepnow_sent_for_lid = True


def step(snap: Snapshot, st: GuardState, cfg: dict[str, Any], now: float) -> tuple[list[tuple[str, ...]], str]:
    actions: list[tuple[str, ...]] = []
    if not snap.lid_closed:
        st.sleepnow_sent_for_lid = False
    p = snap.pressure
    st.critical_ticks = st.critical_ticks + 1 if p == "Critical" else 0
    st.serious_ticks = st.serious_ticks + 1 if p == "Serious" else 0
    st.nominal_ticks = st.nominal_ticks + 1 if p == "Nominal" else 0

    awake = snap.lid_closed or snap.disablesleep == 1
    crit = awake and st.critical_ticks >= cfg["critical_sustained_ticks"]
    ser = awake and st.serious_ticks >= cfg["serious_sustained_ticks"]
    if crit or ser:
        cool = cfg["critical_cooldown_s"] if crit else cfg["serious_cooldown_s"]
        st.cooldown_until = max(st.cooldown_until, now + cool)
        st.nominal_ticks = 0
        _set_ds(0, snap.disablesleep, actions)
        _sleep_once(snap, st, actions)
        return actions, f"THERMAL_TRIP:{'CRITICAL' if crit else 'SERIOUS'}"

    low_batt = snap.battery_pct is not None and snap.battery_pct < cfg["min_battery_pct"]
    if not snap.on_ac or low_batt:
        _set_ds(0, snap.disablesleep, actions)
        _sleep_once(snap, st, actions)
        return actions, "POWER_SAFE:LOW_BATT" if low_batt else "POWER_SAFE:ON_BATTERY"

    if now < st.cooldown_until:
        st.nominal_ticks = 0
        _set_ds(0, snap.disablesleep, actions)
        return actions, "THERMAL_COOLDOWN"

    if st.cooldown_until > 0.0:
        if p == "Nominal" and st.nominal_ticks >= cfg["recovery_nominal_ticks"]:
            st.cooldown_until = 0.0
            st.sleepnow_sent_for_lid = False
            _set_ds(1 if snap.lid_closed else 0, snap.disablesleep, actions)
            return actions, "THERMAL_RECOVER"
        _set_ds(0, snap.disablesleep, actions)
        return actions, "THERMAL_WAIT_NOMINAL"

    tgt = 1 if snap.lid_closed else 0
    _set_ds(tgt, snap.disablesleep, actions)
    return actions, "AC_LID_CLOSED_AWAKE" if tgt else "AC_LID_OPEN_DEFAULT"


def _run_cmd(cmd: tuple[str, ...], timeout: float = 5.0) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def read_snapshot(runner: Callable[..., tuple[int, str]] = _run_cmd) -> Snapshot:
    _, ps = runner(("pmset", "-g", "ps"))
    _, g = runner(("pmset", "-g"))
    _, io = runner(("ioreg", "-r", "-k", "AppleClamshellState", "-d", "4"))
    on_ac, batt = parse_pmset_ps(ps)
    rc, pm = runner(("/usr/bin/powermetrics", "--samplers", "thermal", "-n", "1", "-i", "100"))
    press = parse_powermetrics_thermal(pm) if rc == 0 else None
    if press is None:
        press = parse_pmset_therm(runner(("pmset", "-g", "therm"))[1])
    return Snapshot(on_ac, batt, parse_ioreg_clamshell(io), parse_pmset_disablesleep(g), press)


def log_event(log_path: str, event: str, snap: Snapshot | None = None, actions: list[tuple[str, ...]] | None = None) -> None:
    rec: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), "event": event}
    if snap is not None:
        rec.update(on_ac=snap.on_ac, battery_pct=snap.battery_pct, lid_closed=snap.lid_closed,
                   disablesleep=snap.disablesleep, pressure=snap.pressure)
    if actions:
        rec["actions"] = [" ".join(a) for a in actions]
    line = json.dumps(rec, ensure_ascii=False)
    try:
        p = Path(log_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        print(line, flush=True)


def reset_disablesleep(log_path: str | None = None, runner: Callable[..., tuple[int, str]] = _run_cmd) -> int:
    rc, _ = runner(("pmset", "-a", "disablesleep", "0"))
    if log_path:
        log_event(log_path, "RESET_DISABLESLEEP_0", actions=[("pmset", "-a", "disablesleep", "0")])
    return rc


def simulate_scenarios(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    st = GuardState()
    a1, e1 = step(Snapshot(True, 85, True, 0, "Nominal"), st, cfg, 100.0)
    a2, e2 = step(Snapshot(False, 80, True, 1, "Nominal"), st, cfg, 110.0)
    st_s, ev_s, a_s = GuardState(), "", []
    for i in range(cfg["serious_sustained_ticks"]):
        a_s, ev_s = step(Snapshot(True, 90, True, 1, "Serious"), st_s, cfg, 200.0 + i * 10)
    a_c, ev_c = step(Snapshot(True, 90, True, 1, "Critical"), GuardState(), cfg, 300.0)
    return [
        {"scenario": "ac_lid_closed", "event": e1, "actions": [" ".join(x) for x in a1]},
        {"scenario": "unplug_on_battery", "event": e2, "actions": [" ".join(x) for x in a2]},
        {"scenario": "reboot_reset", "event": "RESET_DISABLESLEEP_0", "actions": ["pmset -a disablesleep 0"]},
        {"scenario": "thermal_serious_and_critical_trip", "event": f"{ev_s} | {ev_c}",
         "actions": [" ".join(x) for x in (*a_s, *a_c)]},
    ]


def _install_reset_handlers(log_path: str, runner: Callable[..., tuple[int, str]] = _run_cmd) -> Callable[[], None]:
    done = {"ran": False}

    def _safe_reset() -> None:
        if not done["ran"]:
            done["ran"] = True
            reset_disablesleep(log_path, runner=runner)

    def _sig(_n: int, _f: Any) -> None:
        _safe_reset()
        raise SystemExit(0)

    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, _sig)
    atexit.register(_safe_reset)
    return _safe_reset


def cmd_run(cfg: dict[str, Any]) -> int:
    _install_reset_handlers(cfg["log_path"])
    reset_disablesleep(cfg["log_path"])
    st = GuardState()
    while True:
        snap = read_snapshot()
        actions, ev = step(snap, st, cfg, time.time())
        if actions or ev.startswith("THERMAL_"):
            for cmd in actions:
                _run_cmd(cmd)
            log_event(cfg["log_path"], ev, snap, actions)
        time.sleep(cfg["poll_interval_s"])


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=argparse.SUPPRESS)
    ap = argparse.ArgumentParser(description="Mac lid-closed AC-only + thermal guard (#113)")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--reset", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("run", parents=[common])
    sub.add_parser("reset", parents=[common])
    sub.add_parser("simulate", parents=[common])
    for name in ("once", "status"):
        sub.add_parser(name, parents=[common]).add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if args.reset or args.cmd == "reset":
        return reset_disablesleep(cfg["log_path"])
    if args.cmd == "simulate":
        for r in simulate_scenarios(cfg):
            print(f"{r['scenario']}: {r['event']} -> {'; '.join(r['actions'])}")
        return 0
    if args.cmd in ("status", "once"):
        snap = read_snapshot()
        actions, ev = step(snap, GuardState(), cfg, time.time())
        if args.cmd == "once":
            for cmd in actions:
                _run_cmd(cmd)
            log_event(cfg["log_path"], ev, snap, actions)
        out = {"event": ev, "on_ac": snap.on_ac, "battery_pct": snap.battery_pct,
               "lid_closed": snap.lid_closed, "disablesleep": snap.disablesleep,
               "pressure": snap.pressure, "actions": [" ".join(a) for a in actions]}
        print(json.dumps(out, ensure_ascii=False) if args.json else out)
        return 0
    if args.cmd == "run":
        return cmd_run(cfg)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
