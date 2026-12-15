"""Yield to a human and to blocking processes. Nothing here ever kills a process or
touches a screen: it only says "not now".

Ported from MoonieX-LineAutomation agent/user_activity.py and agent/blocking_procs.py.
The process list is data, not code: env `BLOCKING_PROCESSES=a.exe,b.exe` wins, then
`<state_dir>/blocking_processes.json` (`{"processes": ["Dota2.exe"]}`).

On winbox, a script that drives the desktop must ALSO hold the PC lease
(ALL_Rules_Winbox_PCLease) and respect CEO_HOLD.json; that is the caller's job and is
documented in docs/design/desktop-ops.md. Never touch terminal64.exe or MT5.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable

BLOCKING_PROCESS_EXIT_CODE = 10
HUMAN_ACTIVE_EXIT_CODE = 12
DEFAULT_BLOCKING_PROCESSES: tuple[str, ...] = ("Dota2.exe",)
CONFIG_NAME = "blocking_processes.json"


class BlockingProcessError(RuntimeError):
    exit_code = BLOCKING_PROCESS_EXIT_CODE

    def __init__(self, names: list[str]):
        self.names = names
        super().__init__("blocking process running: " + ", ".join(names))


class HumanActiveError(RuntimeError):
    exit_code = HUMAN_ACTIVE_EXIT_CODE

    def __init__(self, idle_s: float, threshold_s: float):
        self.idle_s, self.threshold_s = idle_s, threshold_s
        super().__init__(f"a human is at the machine (idle {idle_s:.0f}s < {threshold_s:.0f}s)")


# ── human activity ─────────────────────────────────────────────────────────────────────────
def idle_seconds() -> float:
    """Seconds since the last keyboard or mouse input. Windows: GetLastInputInfo.
    Linux with an X display and `xprintidle`: that. Headless (Contabo): infinity, because no
    human can be at the keyboard; a Browser Home is guarded by home_lock and by the driver's
    "page was changed under me" check instead."""
    if sys.platform == "win32":
        import ctypes
        import ctypes.wintypes as wt

        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):  # type: ignore[attr-defined]
            return float("inf")
        tick = ctypes.windll.kernel32.GetTickCount()  # type: ignore[attr-defined]
        return ((tick - info.dwTime) & 0xFFFFFFFF) / 1000.0
    if os.environ.get("DISPLAY") and shutil.which("xprintidle"):
        try:
            out = subprocess.run(["xprintidle"], capture_output=True, text=True, timeout=5, check=False).stdout
            return int(out.strip()) / 1000.0
        except (ValueError, OSError, subprocess.SubprocessError):
            return float("inf")
    return float("inf")


def ensure_human_absent(
    threshold_s: float = 300.0,
    *,
    idle_fn: Callable[[], float] = idle_seconds,
) -> None:
    idle = idle_fn()
    if idle < threshold_s:
        raise HumanActiveError(idle, threshold_s)


# ── blocking processes ─────────────────────────────────────────────────────────────────────
def _clean(names: Iterable[object]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for n in names:
        s = str(n or "").strip()
        if s and s.casefold() not in seen:
            seen.add(s.casefold())
            out.append(s)
    return out


def load_blocklist(state_dir: Path | None, env: dict | None = None) -> list[str]:
    env = os.environ if env is None else env
    raw = (env.get("BLOCKING_PROCESSES") or "").strip()
    if raw:
        return _clean(raw.split(","))
    if state_dir is None:
        return list(DEFAULT_BLOCKING_PROCESSES)
    path = Path(state_dir) / CONFIG_NAME
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            procs = data.get("processes") if isinstance(data, dict) else data
            if isinstance(procs, list):
                return _clean(procs)
    except (OSError, ValueError):
        pass
    return list(DEFAULT_BLOCKING_PROCESSES)


def running_process_names() -> set[str]:
    """Lower-cased names of running processes ('dota2.exe' on Windows, comm on POSIX)."""
    try:
        if sys.platform == "win32":
            cp = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=20, check=False)
            names = set()
            for line in (cp.stdout or "").splitlines():
                parts = [p.strip().strip('"') for p in line.split('","')]
                if parts and parts[0]:
                    names.add(parts[0].strip('"').casefold())
            return names
        cp = subprocess.run(["ps", "-eo", "comm="], capture_output=True, text=True, timeout=20, check=False)
        return {ln.strip().casefold() for ln in (cp.stdout or "").splitlines() if ln.strip()}
    except (OSError, subprocess.SubprocessError):
        return set()


def find_blocking(running: Iterable[str], blocklist: Iterable[str]) -> list[str]:
    """Pure: which blocklist names appear in `running` (case-insensitive; on POSIX `comm` is
    cut at 15 chars and has no '.exe', so a name matches with or without the suffix)."""
    run = {r.casefold() for r in running}
    hits: list[str] = []
    for b in blocklist:
        bl = b.casefold()
        stem = bl[:-4] if bl.endswith(".exe") else bl
        if bl in run or stem in run or stem[:15] in run:
            hits.append(b)
    return hits


def ensure_clear(
    state_dir: Path | None,
    *,
    running_fn: Callable[[], set[str]] = running_process_names,
    env: dict | None = None,
) -> None:
    """Raise BlockingProcessError if any listed process runs. Never kills anything."""
    hits = find_blocking(running_fn(), load_blocklist(state_dir, env))
    if hits:
        raise BlockingProcessError(hits)
